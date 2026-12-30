#!/usr/bin/env python3
"""Demo A — a private document assistant that runs entirely on your PC.

The idea is simple: the app reads a (fictional) office manual, picks the
sections that look relevant to the question, and asks a local Ollama model
to answer using only those sections. Every answer ends with the section it
came from, so you can check it yourself.

Nothing here talks to the internet. It only needs Python's standard library
(plus Tkinter for the window) and a local Ollama instance. Requests ignore the
system proxy and redirects, so they always go straight to the local server.

Usage:
    python assistente_privado.py
    python assistente_privado.py --ask "Qual é o prazo máximo de pagamento?" --marker out.json --autoclose 4
    python assistente_privado.py --cli "Pergunta?"
"""
from __future__ import annotations

import argparse
import ctypes
import http.client
import json
import math
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

# Inside Docker Compose, OLLAMA_URL points to the bundled "ollama" service.
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").strip() or "http://127.0.0.1:11434"
MODEL = "qwen3:8b"
MANUAL = Path(__file__).resolve().parent / "manual_escritorio.md"
FILE_LABEL = "manual_escritorio.md"

# HUD colours shared by all the demos: dark navy background, cyan highlights.
BG = "#03070f"
HEADER_BG = "#050d1b"
CARD = "#081a30"
CHAT_HEAD = "#071427"
INPUT_BG = "#050e1c"
BORDER = "#16375c"
TEXT = "#eaf6ff"
MUTED = "#86a6cc"
DIM = "#5b7899"
ACCENT = "#00e5ff"
ACCENT_BRIGHT = "#b9f6ff"
ACCENT2 = "#9b7bff"
OK = "#2fffb0"
WARN = "#ffc857"
ERR = "#ff5470"

# Words that add nothing to a search. Both languages are here because the
# manual is in Portuguese but someone may type an English question.
STOPWORDS = set(
    """a o e de da do das dos que qual quais para por com sem um uma uns umas em no na nos nas ao aos
    à às é são ser está estão como quando onde porque quanto quanta quantos quantas me te se lhe os as
    mais menos já não nem ou entre sobre após até cada seu sua seus suas meu minha este esta isso isto
    esse essa aquele aquela tenho temos posso podemos devo devemos the of and to in for is are on with
    what which how much many can i my do does""".split()
)

# Three ready-made questions shown as buttons under the input box.
SUGGESTIONS: list[tuple[str, str]] = [
    (
        "Prazo de pagamento",
        "Qual é o prazo máximo de pagamento a fornecedores e que aprovação é necessária para faturas acima de 1500 €?",
    ),
    (
        "IA pública com clientes",
        "Posso usar uma ferramenta de IA pública para resumir documentos de clientes?",
    ),
    (
        "Prazos de IVA e DMR",
        "Até que dia do mês seguinte tenho de entregar a declaração mensal de IVA e a DMR?",
    ),
]

# The model is told to stick to the excerpts we give it and to cite the section.
SYSTEM_PROMPT = (
    "És o assistente privado do Escritório Atlântico. Responde em português europeu, "
    "em 1 a 3 frases, apenas com base nos trechos do manual fornecidos. "
    "Termina com a citação no formato (Manual, secção N). "
    "Se a resposta não estiver nos trechos, diz que não encontrou no manual."
)


# ---------------------------------------------------------------------------
# Searching the manual. This is plain keyword matching, no vector database —
# for a single document it is faster, free and easy to explain.
# ---------------------------------------------------------------------------
@dataclass
class Section:
    number: str
    title: str
    body: str

    @property
    def heading(self) -> str:
        return f"secção {self.number} — {self.title}"


# Everything we want to show in the window after one question.
@dataclass
class Answer:
    question: str
    text: str
    sources: list[Section]
    elapsed: float
    error: str = ""


def _strip_accents(text: str) -> str:
    # "fatura" with or without accents should match, so we drop the accents.
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def tokenize(text: str) -> list[str]:
    """Break text into lowercase words, dropping stopwords and plurals."""
    low = _strip_accents(text.lower())
    out: list[str] = []
    for word in re.findall(r"[a-z0-9]+", low):
        if word in STOPWORDS or len(word) < 2:
            continue
        if len(word) > 4 and word.endswith("s"):
            word = word[:-1]
        out.append(word)
    return out


def load_sections(path: Path = MANUAL) -> list[Section]:
    """Split the Markdown manual on its "## " headings."""
    text = path.read_text(encoding="utf-8")
    blocks = re.split(r"(?m)^##\s+", text)
    sections: list[Section] = []
    for block in blocks[1:]:
        head, _, body = block.partition("\n")
        match = re.match(r"(\d+)\.\s*(.+)", head.strip())
        number = match.group(1) if match else str(len(sections) + 1)
        title = match.group(2).strip() if match else head.strip()
        sections.append(Section(number=number, title=title, body=body.strip()))
    return sections


def retrieve(question: str, sections: list[Section], k: int = 2) -> list[tuple[float, Section]]:
    """Return the k sections that share the most words with the question.

    A word in the section title counts three times as much as one in the body.
    That is enough to pick the right section in our ten-section manual.
    """
    query = set(tokenize(question))
    if not query:
        return []
    scored: list[tuple[float, Section]] = []
    for section in sections:
        title_tokens = set(tokenize(section.title))
        body_tokens = tokenize(section.body)
        counts: dict[str, int] = {}
        for token in body_tokens:
            counts[token] = counts.get(token, 0) + 1
        score = 0.0
        for token in query:
            if token in title_tokens:
                score += 3.0
            if token in counts:
                score += min(3, counts[token])
        if score > 0:
            scored.append((score, section))
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[:k]


# ---------------------------------------------------------------------------
# Talking to Ollama on localhost. urllib is enough, so there is no SDK to install.
# ---------------------------------------------------------------------------
# Loopback addresses, plus the two names that only resolve to your own PC inside
# Docker Compose ("ollama" is the bundled service, "host.docker.internal" is the host).
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "ollama", "host.docker.internal"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: the request must be answered by the local Ollama itself."""

    def redirect_request(self, *args, **kwargs):  # noqa: D102
        return None


# An opener WITHOUT the system proxy: on office PCs with a proxy configured,
# urllib would otherwise send 127.0.0.1 requests (manual excerpts, questions)
# through that proxy instead of talking directly to Ollama on this PC.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _check_local_url(url: str) -> str:
    """Refuse any Ollama URL that is not on this PC, so the manual never leaves it."""
    cleaned = (url or "").strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ValueError("URL inválido para o Ollama local.")
    try:
        parsed = urllib.parse.urlparse(cleaned)
        port = parsed.port  # raises ValueError for a non-numeric or out-of-range port
    except ValueError as exc:
        raise ValueError("URL inválido para o Ollama local.") from exc
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in _LOCAL_HOSTS:
        raise ValueError(
            "Por privacidade, o endereço do Ollama tem de ser local "
            "(127.0.0.1, localhost, ::1, host.docker.internal, ou o serviço 'ollama' dentro do Docker)."
        )
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("URL inválido para o Ollama local.")
    return cleaned


def _ollama_chat(
    question: str,
    context: str,
    *,
    url: str = OLLAMA_URL,
    model: str = MODEL,
    timeout: float = 180.0,
) -> str:
    try:
        url = _check_local_url(url)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    # Low temperature keeps the answer close to the text in the manual.
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"PERGUNTA: {question}\n\nTRECHOS DO MANUAL:\n{context}"},
        ],
        "stream": False,
        "think": False,
        "options": {"temperature": 0.1, "num_ctx": 4096, "num_predict": 200},
    }
    data = json.dumps(body).encode("utf-8")
    endpoint = f"{url.rstrip('/')}/api/chat"
    last_err = ""
    # Give it up to three tries: Ollama can hiccup while loading the model.
    for attempt in range(3):
        request = urllib.request.Request(endpoint, data=data, headers={"Content-Type": "application/json"})
        try:
            with OPENER.open(request, timeout=timeout) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            last_err = f"HTTP {exc.code}"
            try:
                payload = json.loads(exc.read().decode("utf-8", errors="replace"))
                if isinstance(payload, dict) and "error" in payload:
                    last_err = str(payload["error"])
            except Exception:
                pass
            if exc.code >= 500 and attempt < 2:
                time.sleep(2.0)
                continue
            raise RuntimeError(f"O Ollama respondeu com erro: {last_err[:200]}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
            raise RuntimeError(f"Não consegui ligar ao Ollama em {url}. A aplicação Ollama está aberta? ({exc})") from exc
        # Ollama can answer with something that is not JSON (a proxy page, a
        # truncated reply). Treat that as a normal error instead of crashing.
        try:
            payload = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"O Ollama devolveu uma resposta inválida: {raw_body[:100]!r}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("O Ollama devolveu uma resposta inválida (formato inesperado).")
        if "error" in payload:
            last_err = str(payload["error"])
            if attempt < 2:
                time.sleep(2.0)
                continue
            raise RuntimeError(f"O Ollama falhou: {last_err[:200]}")
        message = payload.get("message")
        content = str(message.get("content") or "").strip() if isinstance(message, dict) else ""
        if content:
            return content
        last_err = "resposta vazia"
    raise RuntimeError(f"O modelo não devolveu resposta ({last_err[:120]}).")


def answer_question(
    question: str,
    sections: list[Section] | None = None,
    *,
    url: str = OLLAMA_URL,
    model: str = MODEL,
) -> Answer:
    """Retrieve the best sections, ask the model, and keep track of the sources."""
    start = time.perf_counter()
    question = (question or "").strip()
    sections = sections if sections is not None else load_sections()
    if not question:
        return Answer(question, "", [], 0.0, "Escreve uma pergunta.")
    hits = retrieve(question, sections, k=2)
    if not hits:
        return Answer(question, "Não encontrei nada sobre isso no manual interno.", [], time.perf_counter() - start)
    # 1,800 characters per section is plenty for this manual and keeps the prompt small.
    context = "\n\n".join(f"[{section.heading}]\n{section.body[:1800]}" for _, section in hits)
    try:
        text = _ollama_chat(question, context, url=url, model=model)
    except RuntimeError as exc:
        return Answer(question, "", [section for _, section in hits], time.perf_counter() - start, str(exc))
    return Answer(question, text, [section for _, section in hits], time.perf_counter() - start)


# ---------------------------------------------------------------------------
# The Tkinter window. It is deliberately simple: one input, one answer box,
# and a small animated "reactor" for the HUD feel.
# ---------------------------------------------------------------------------
def _enable_dpi_awareness() -> None:
    # Without this the window looks blurry on Windows laptops with scaling above 100%.
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def _bind_hover(btn, normal_bg: str, hover_bg: str, normal_fg: str, hover_fg: str, normal_border: str, hover_border: str) -> None:
    """Swap a button's colours while the mouse is over it (Tk has no hover styling)."""
    btn.bind("<Enter>", lambda _e: btn.configure(bg=hover_bg, fg=hover_fg, highlightbackground=hover_border))
    btn.bind("<Leave>", lambda _e: btn.configure(bg=normal_bg, fg=normal_fg, highlightbackground=normal_border))


class AssistenteApp:
    """The demo window. The model call runs in a background thread so the UI never freezes."""

    W, H = 780, 670

    def __init__(
        self,
        root,
        *,
        auto_question: str | None = None,
        autoclose_s: float = 0.0,
        marker_path: str | None = None,
        model: str = MODEL,
        url: str = OLLAMA_URL,
    ) -> None:
        import tkinter as tk
        from tkinter import font as tkfont

        self.tk = tk
        self.root = root
        self.model = model
        self.url = url
        self.marker_path = Path(marker_path) if marker_path else None
        self.autoclose_s = autoclose_s
        self.sections = load_sections()
        self._busy = False
        self._closing = False
        self._pulse = 0.0

        # Pick fonts that ship with Windows, falling back to Tk's defaults.
        families = set(tkfont.families(root))
        self.f_mono = next((f for f in ("Cascadia Mono", "Consolas", "Courier New") if f in families), "TkFixedFont")
        self.f_display = "Bahnschrift" if "Bahnschrift" in families else ("Segoe UI" if "Segoe UI" in families else "TkDefaultFont")
        self.f_ui = "Segoe UI" if "Segoe UI" in families else "TkDefaultFont"
        self.f_bold = "Segoe UI Semibold" if "Segoe UI Semibold" in families else self.f_ui

        root.title("Assistente Privado · Demo A")
        root.configure(bg=BG)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        x = max(20, (sw - self.W) // 2)
        y = max(20, (sh - self.H - 40) // 2)
        root.geometry(f"{self.W}x{self.H}+{x}+{y}")
        root.minsize(700, 580)
        root.attributes("-topmost", True)
        root.protocol("WM_DELETE_WINDOW", self._close)
        root.grid_columnconfigure(0, weight=1)
        root.grid_rowconfigure(3, weight=1)

        self._build_ui()
        self._animate_reactor()
        # Used for screenshots: ask a question automatically once the window is up.
        if auto_question:
            root.after(600, lambda: self._ask_question(auto_question))

    # -- building the window ------------------------------------------------
    def _build_ui(self) -> None:
        tk = self.tk
        root = self.root

        # Top bar with the demo name and a "100% local" badge.
        strip = tk.Frame(root, bg=HEADER_BG)
        strip.grid(row=0, column=0, sticky="ew")
        tk.Label(
            strip, text="◢  ASSISTENTE PRIVADO  ·  DEMO A", bg=HEADER_BG, fg=ACCENT,
            font=(self.f_mono, 8, "bold"), padx=18, pady=7,
        ).pack(side="left")
        tk.Label(
            strip, text="● 100% local · sem nuvem", bg=HEADER_BG, fg=OK,
            font=(self.f_mono, 8), padx=18,
        ).pack(side="right")
        tk.Frame(root, bg=ACCENT, height=2).grid(row=1, column=0, sticky="ew")

        # Header: animated reactor on the left, title and subtitle on the right.
        head = tk.Frame(root, bg=BG)
        head.grid(row=2, column=0, sticky="ew", padx=18, pady=(14, 6))
        self.reactor = tk.Canvas(head, width=64, height=64, bg=BG, highlightthickness=0, bd=0)
        self.reactor.pack(side="left", padx=(0, 14))
        self._draw_reactor()
        titles = tk.Frame(head, bg=BG)
        titles.pack(side="left", fill="x", expand=True)
        tk.Label(
            titles, text="Assistente Privado", bg=BG, fg=ACCENT, font=(self.f_display, 20, "bold"),
        ).pack(anchor="w")
        tk.Label(
            titles, text="Escritório Atlântico  ·  manual interno fictício  ·  respostas com fonte",
            bg=BG, fg=MUTED, font=(self.f_ui, 9),
        ).pack(anchor="w", pady=(1, 0))

        # Main area: question field, suggestion buttons and the answer card.
        body = tk.Frame(root, bg=BG)
        body.grid(row=3, column=0, sticky="nsew", padx=18, pady=(4, 8))
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(3, weight=1)

        tk.Label(
            body, text="PERGUNTA", bg=BG, fg=ACCENT2, font=(self.f_mono, 8, "bold"),
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))

        row = tk.Frame(body, bg=BG)
        row.grid(row=1, column=0, sticky="ew")
        row.grid_columnconfigure(0, weight=1)
        self.entry_box = tk.Frame(row, bg=INPUT_BG, highlightthickness=1, highlightbackground=BORDER)
        self.entry_box.grid(row=0, column=0, sticky="ew")
        self.entry = tk.Entry(
            self.entry_box, bg=INPUT_BG, fg=TEXT, insertbackground=ACCENT, relief="flat",
            font=(self.f_ui, 11), bd=0, highlightthickness=0,
        )
        self.entry.pack(fill="x", padx=12, pady=10)
        self.entry.bind("<Return>", lambda _e: self._ask_from_entry())
        self.entry.bind("<FocusIn>", lambda _e: self.entry_box.configure(highlightbackground=ACCENT))
        self.entry.bind("<FocusOut>", lambda _e: self.entry_box.configure(highlightbackground=BORDER))
        self.ask_btn = tk.Button(
            row, text="PERGUNTAR  ▸", command=self._ask_from_entry, bg=ACCENT, fg="#02131f",
            activebackground=ACCENT_BRIGHT, activeforeground="#02131f", disabledforeground="#2b4f63",
            relief="flat", bd=0, highlightthickness=0, cursor="hand2",
            font=(self.f_mono, 8, "bold"), padx=16, pady=10, takefocus=0,
        )
        self.ask_btn.grid(row=0, column=1, padx=(8, 0), sticky="ns")

        # Quick question chips, so a visitor can try the demo with one click.
        sug = tk.Frame(body, bg=BG)
        sug.grid(row=2, column=0, sticky="ew", pady=(9, 10))
        tk.Label(sug, text="Sugestões:", bg=BG, fg=DIM, font=(self.f_mono, 8)).pack(side="left", padx=(0, 8))
        for label, question in SUGGESTIONS:
            chip = tk.Button(
                sug, text=label, command=lambda q=question: self._ask_question(q), bg=CARD, fg="#cfe6ff",
                activebackground="#12365c", activeforeground="#ffffff", relief="flat", bd=0,
                highlightthickness=1, highlightbackground=BORDER, cursor="hand2",
                font=(self.f_ui, 8), padx=9, pady=4, takefocus=0,
            )
            chip.pack(side="left", padx=(0, 6))
            _bind_hover(chip, CARD, "#12365c", "#cfe6ff", "#ffffff", BORDER, ACCENT)

        # Answer card: a small status bar on top and a read-only text area below.
        card = tk.Frame(body, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        card.grid(row=3, column=0, sticky="nsew")
        card.grid_columnconfigure(0, weight=1)
        card.grid_rowconfigure(1, weight=1)
        bar = tk.Frame(card, bg=CHAT_HEAD)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        tk.Label(
            bar, text="◆  RESPOSTA", bg=CHAT_HEAD, fg=ACCENT, font=(self.f_mono, 8, "bold"),
            padx=12, pady=6,
        ).pack(side="left")
        self.status_label = tk.Label(bar, text="pronto", bg=CHAT_HEAD, fg=DIM, font=(self.f_mono, 8), padx=12)
        self.status_label.pack(side="right")

        self.answer = tk.Text(
            card, bg="#040a15", fg=TEXT, relief="flat", bd=0, wrap="word", padx=14, pady=12,
            font=(self.f_ui, 10), highlightthickness=0, cursor="arrow", state="disabled",
            spacing1=2, spacing2=3, spacing3=3,
        )
        self.answer.grid(row=1, column=0, sticky="nsew")
        scroll = tk.Scrollbar(
            card, command=self.answer.yview, bg=CARD, troughcolor="#040a15", activebackground="#0f8fb0",
            relief="flat", bd=0, width=9, highlightthickness=0,
        )
        scroll.grid(row=1, column=1, sticky="ns")
        self.answer.configure(yscrollcommand=scroll.set)

        # Text tags give each part of the answer its own colour and size.
        self.answer.tag_configure("q_label", foreground=ACCENT2, font=(self.f_mono, 8, "bold"), lmargin1=2, lmargin2=2)
        self.answer.tag_configure("question", foreground="#cfe6ff", font=(self.f_ui, 10), lmargin1=2, lmargin2=2, spacing3=4)
        self.answer.tag_configure("a_label", foreground=ACCENT, font=(self.f_mono, 8, "bold"), spacing1=12, lmargin1=2, lmargin2=2)
        self.answer.tag_configure("answer", foreground="#f4fbff", font=(self.f_ui, 12), lmargin1=2, lmargin2=2, spacing1=4, spacing3=6)
        self.answer.tag_configure("s_label", foreground=OK, font=(self.f_mono, 8, "bold"), spacing1=12, lmargin1=2, lmargin2=2)
        self.answer.tag_configure("source", foreground=ACCENT_BRIGHT, font=(self.f_mono, 9, "bold"), lmargin1=2, lmargin2=2, spacing3=2)
        self.answer.tag_configure("also", foreground=MUTED, font=(self.f_mono, 8), lmargin1=2, lmargin2=2, spacing3=2)
        self.answer.tag_configure("hint", foreground=MUTED, font=(self.f_ui, 10), lmargin1=2, lmargin2=2, spacing1=4)
        self.answer.tag_configure("error", foreground=ERR, font=(self.f_ui, 10), lmargin1=2, lmargin2=2)
        self._show_hint()

        # Footer with the model name and the privacy reminder.
        foot = tk.Frame(root, bg=HEADER_BG)
        foot.grid(row=4, column=0, sticky="ew")
        tk.Label(
            foot, text=f"Modelo: {self.model}  ·  Ollama local ({urllib.parse.urlparse(self.url).hostname or self.url})  ·  os dados nunca saem deste PC",
            bg=HEADER_BG, fg=DIM, font=(self.f_mono, 7), padx=18, pady=7,
        ).pack(side="left")
        tk.Label(foot, text="demos/A", bg=HEADER_BG, fg=DIM, font=(self.f_mono, 7), padx=18).pack(side="right")

    def _draw_reactor(self) -> None:
        """Draw the static parts of the HUD reactor once; _animate_reactor spins the arcs."""
        c = self.reactor
        c.create_oval(1, 1, 63, 63, outline="#08243a", width=1)
        c.create_oval(4, 4, 60, 60, outline="#0c3a56", width=1)
        self._r_ticks = c.create_arc(3, 3, 61, 61, start=0, extent=359, style="arc", outline="#1e7ea3", width=2, dash=(2, 6))
        self._r_outer = c.create_arc(8, 8, 56, 56, start=0, extent=74, style="arc", outline=ACCENT, width=3)
        self._r_outer2 = c.create_arc(8, 8, 56, 56, start=190, extent=26, style="arc", outline="#0f8fb0", width=2)
        self._r_mid = c.create_arc(16, 16, 48, 48, start=0, extent=120, style="arc", outline=ACCENT2, width=2, dash=(4, 4))
        self._r_mid2 = c.create_arc(16, 16, 48, 48, start=180, extent=60, style="arc", outline="#5a4bb0", width=1, dash=(4, 4))
        self._r_inner = c.create_arc(22, 22, 42, 42, start=0, extent=110, style="arc", outline=ACCENT_BRIGHT, width=2)
        self._r_glow = c.create_oval(25, 25, 39, 39, outline="#116a86", width=1)
        self._r_core = c.create_oval(28, 28, 36, 36, fill="#d9fbff", outline="#7fe7ff", width=1)

    def _animate_reactor(self) -> None:
        """Spin the rings a little faster while the model is thinking."""
        if self._closing:
            return
        try:
            speed = 3.2 if self._busy else 0.9
            self._pulse = (self._pulse + speed) % 360.0
            phase = self._pulse
            c = self.reactor
            c.itemconfigure(self._r_outer, start=phase)
            c.itemconfigure(self._r_outer2, start=(phase * 0.6 + 200.0) % 360.0)
            c.itemconfigure(self._r_mid, start=(-phase * 0.8) % 360.0)
            c.itemconfigure(self._r_mid2, start=(-phase * 0.5 + 150.0) % 360.0)
            c.itemconfigure(self._r_inner, start=(-phase * 1.5) % 360.0)
            c.itemconfigure(self._r_ticks, start=(phase * 0.25) % 360.0)
            beat = math.sin(math.radians(phase * (4.5 if self._busy else 2.0)))
            radius = (7.5 if self._busy else 5.6) + (1.6 if self._busy else 1.0) * beat
            c.coords(self._r_core, 32 - radius, 32 - radius, 32 + radius, 32 + radius)
            glow = radius + 4.0 + 1.0 * beat
            c.coords(self._r_glow, 32 - glow, 32 - glow, 32 + glow, 32 + glow)
        except Exception:
            return
        self.root.after(70 if self._busy else 95, self._animate_reactor)

    # -- button handlers and background work --------------------------------
    def _set_answer(self, parts: list[tuple[str, str]]) -> None:
        # Replace everything in the answer box. Each part is a (tag, text) pair.
        widget = self.answer
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        for tag, text in parts:
            widget.insert("end", text, (tag,))
        widget.configure(state="disabled")
        widget.yview_moveto(0.0)

    def _show_hint(self) -> None:
        # Friendly text shown before the first question.
        self._set_answer([
            ("hint", "Escreve uma pergunta ou escolhe uma sugestão acima.\n"),
            ("hint", "O assistente lê apenas o manual interno (fictício) e responde sempre com a fonte.\n"),
            ("hint", "Tudo corre no teu PC: o modelo é local e não há ligação à internet."),
        ])

    def _ask_from_entry(self) -> None:
        self._ask_question(self.entry.get())

    def _ask_question(self, question: str) -> None:
        # Ignore clicks while another question is still being answered.
        question = (question or "").strip()
        if self._busy or not question:
            return
        self.entry.delete(0, "end")
        self.entry.insert(0, question)
        self._busy = True
        self.ask_btn.configure(state="disabled", text="A PENSAR…")
        self.status_label.configure(text="a consultar o manual local…", fg=WARN)
        self._set_answer([("hint", "A procurar os trechos certos no manual e a perguntar ao modelo local…")])
        # Run the model call off the UI thread; otherwise the window would freeze.
        threading.Thread(target=self._worker, args=(question,), daemon=True).start()

    def _worker(self, question: str) -> None:
        try:
            result = answer_question(question, self.sections, url=self.url, model=self.model)
        except Exception as exc:  # last line of defence: never leave the window on "A PENSAR…"
            result = Answer(question, "", [], 0.0, f"Erro inesperado: {exc}")
        # Tk is not thread-safe, so hand the result back to the main loop.
        try:
            self.root.after(0, lambda: self._on_answer(result))
        except Exception:
            pass

    def _on_answer(self, result: Answer) -> None:
        """Show the model's answer, the source section, and the elapsed time."""
        if self._closing:
            return
        self._busy = False
        self.ask_btn.configure(state="normal", text="PERGUNTAR  ▸")
        if result.error:
            self.status_label.configure(text="sem resposta", fg=ERR)
            self._set_answer([
                ("q_label", "▸ PERGUNTA\n"), ("question", result.question + "\n"),
                ("a_label", "▲ NÃO FOI POSSÍVEL RESPONDER\n"), ("error", result.error + "\n"),
            ])
        else:
            parts: list[tuple[str, str]] = [
                ("q_label", "▸ PERGUNTA\n"),
                ("question", result.question + "\n"),
                ("a_label", "◆ RESPOSTA\n"),
                ("answer", result.text.strip() + "\n"),
            ]
            # Always show where the answer came from. The second section, if any,
            # is listed as "also checked" so the citation stays honest.
            if result.sources:
                top = result.sources[0]
                parts.append(("s_label", "▸ FONTE\n"))
                parts.append(("source", f"{FILE_LABEL} · secção {top.number} — {top.title}\n"))
                if len(result.sources) > 1:
                    other = result.sources[1]
                    parts.append(("also", f"também consultado: secção {other.number} — {other.title}\n"))
            self.status_label.configure(text=f"resposta local · {result.elapsed:.1f} s", fg=OK)
            self._set_answer(parts)
        self._write_marker(result)
        # Only used when taking screenshots automatically; also closes on errors.
        if self.autoclose_s > 0:
            self.root.after(int(self.autoclose_s * 1000), self._close)

    def _write_marker(self, result: Answer) -> None:
        """Save the answer and window position to JSON (handy for screenshot scripts)."""
        if not self.marker_path:
            return
        try:
            self.root.update_idletasks()
            payload = {
                "rect": [self.root.winfo_rootx(), self.root.winfo_rooty(), self.root.winfo_width(), self.root.winfo_height()],
                "question": result.question,
                "answer": result.text,
                "sources": [f"secção {s.number} — {s.title}" for s in result.sources],
                "elapsed": round(result.elapsed, 2),
                "error": result.error,
            }
            self.marker_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _close(self) -> None:
        self._closing = True
        # The flag above stops the animation loop before the window is destroyed.
        try:
            self.root.destroy()
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Demo A — private document assistant (local Ollama)")
    parser.add_argument("--ask", help="pergunta a colocar automaticamente ao abrir a janela")
    parser.add_argument("--autoclose", type=float, default=0.0, help="fechar a janela N segundos depois de responder")
    parser.add_argument("--marker", help="ficheiro JSON onde escrever o resultado e a posição da janela")
    parser.add_argument("--cli", action="append", help="modo texto: faz a pergunta, imprime e sai (pode repetir)")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument(
        "--url",
        default=OLLAMA_URL,
        help="endereço do Ollama local (127.0.0.1, localhost, ::1, host.docker.internal ou 'ollama' no Docker)",
    )
    args = parser.parse_args(argv)
    try:
        args.url = _check_local_url(args.url)
    except ValueError as exc:
        parser.error(str(exc))

    # Text mode: handy for quick checks or automated tests, no window needed.
    if args.cli:
        sections = load_sections()
        failed = 0
        for question in args.cli:
            result = answer_question(question, sections, url=args.url, model=args.model)
            print("=" * 72)
            print("PERGUNTA:", result.question)
            if result.error:
                failed += 1
                print("ERRO:", result.error)
            else:
                print("RESPOSTA:", result.text)
                for index, source in enumerate(result.sources):
                    label = "FONTE:" if index == 0 else "TAMBÉM:"
                    print(label, f"secção {source.number} — {source.title}")
            print(f"({result.elapsed:.1f} s)")
        return 1 if failed else 0

    # Normal mode: open the Tkinter window.
    _enable_dpi_awareness()
    import tkinter as tk

    root = tk.Tk()
    AssistenteApp(
        root,
        auto_question=args.ask,
        autoclose_s=args.autoclose,
        marker_path=args.marker,
        model=args.model,
        url=args.url,
    )
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
