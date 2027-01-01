# Private document assistant (Demo A)

A small Windows app that answers questions about an office manual and cites the section
it used. It runs on your PC, asks a local Ollama model, and sends nothing to the cloud.

## What you received

| File | What it is |
|---|---|
| `INSTALL.bat` | Double-click this for the guided Windows setup: checks Python and Ollama, downloads the model once and starts the app |
| `install_app.py` | Helper used by `INSTALL.bat` (`--check` reports what is installed without changing anything) |
| `assistente_privado.py` | The app: a Tkinter window and a text mode (`--cli`) |
| `manual_escritorio.md` | The synthetic office manual the app reads (10 numbered sections) |
| `capturas/` | Three screenshots of the demo questions |
| `README.md` | This tutorial |

The interface is in Portuguese (it was made for a Portuguese office); the app, the manual
and the questions work exactly as described below.

## Easy setup (Windows)

1. Double-click `INSTALL.bat` in this folder.
2. Follow the messages in the black window. If Ollama is missing it opens ollama.com and
   waits for you; if Python is missing or older than 3.12 it opens python.org and asks you to
   run `INSTALL.bat` again afterwards.
3. The first run downloads the model once (several GB); after that the app starts offline.

The setup needs no administrator rights, changes no Windows settings and asks for no
passwords. It changes nothing in this folder; the only addition outside it is the AI model,
which Ollama stores in its own models folder (`%USERPROFILE%\.ollama`). To open the app again
later, double-click `INSTALL.bat` again. The manual steps below do the same thing by hand.

## Before you start

- Windows 10 or 11.
- Python 3.12 or newer from [python.org](https://www.python.org/downloads/) with Tkinter
  (the installer includes it). No `pip install` is needed: the app uses only the standard
  library.
- Ollama from [ollama.com](https://ollama.com), running on `127.0.0.1:11434`.
- The model:

  ```powershell
  ollama pull qwen3:8b
  ```

**Docker alternative** — only if you have the full repository (the `docker-compose.yml`
file at its root). From the repository root, with Docker Desktop running:

```powershell
docker compose --profile tools build
docker compose up -d
docker compose run --rm tools a --cli "Qual é o prazo máximo de pagamento a fornecedores?"
docker compose run --rm gui a     # window, Windows 11 + WSLg only
```

## Quick start

The easiest way on Windows is `INSTALL.bat` (see above). By hand, from this folder:

```powershell
ollama pull qwen3:8b
python assistente_privado.py
python assistente_privado.py --cli "Qual é o prazo máximo de pagamento a fornecedores?"
```

The first command opens the window; the second prints one answer and exits. In Docker,
use `docker compose run --rm tools a --cli "..."` (the image already contains the manual).

## Step-by-step tutorial

1. **Open the window**: `python assistente_privado.py`. You see the dark window
   "Assistente Privado", an input box, three suggestion buttons ("Prazo de pagamento",
   "IA pública com clientes", "Prazos de IVA e DMR"), the answer card and a footer with
   the model name and `Ollama local (127.0.0.1)`. Windowed mode needs a desktop session.
2. **Ask a question**: click a suggestion or type your own question and press Enter (or
   click `PERGUNTAR ▸`). While the model works the button reads `A PENSAR…`.
3. **Read the answer**: the card shows `▸ PERGUNTA`, `◆ RESPOSTA`, then `▸ FONTE` with
   `manual_escritorio.md · secção N — <title>`. If a second section was also checked it
   is listed as `também consultado: secção M — <title>`. The status line shows
   `resposta local · X s`.
4. **Same thing in text mode**, one or more questions at once:

   ```powershell
   python assistente_privado.py --cli "Qual é o prazo máximo de pagamento a fornecedores?" --cli "Posso usar uma ferramenta de IA pública para resumir documentos de clientes?"
   ```

   Each answer is printed as `PERGUNTA:`, `RESPOSTA:`, `FONTE:`, optionally `TAMBÉM:`,
   and `(X.X s)`. Exit code is 0 if every question was answered, 1 if any failed.
5. **Expected result** with the shipped manual (from the tested run, in Portuguese):

   | Question in the window | Answer given | Cited section |
   |---|---|---|
   | Prazo de pagamento | 30 days after the invoice date; the Director must approve anything above €1,500 | 3 — Receção e registo de faturas |
   | IA pública com clientes | No, it is not allowed | 7 — Segurança da informação e privacidade |
   | Prazos de IVA e DMR | VAT by day 20, DMR by day 10 | 4 — Prazos fiscais |

   The model phrases its answer and the wording can vary slightly between runs; the
   cited section number and title come from the manual, not from the model. An unrelated
   question such as `Qual é a receita de bolo de chocolate?` prints
   `Não encontrei nada sobre isso no manual interno.` and exits with code 0.

## Using it with your own manual

- **Replace `manual_escritorio.md`** in this folder with your own file (same filename,
  UTF-8). There is no option to choose another filename.
- **Format**: every section starts with a line `## N. Title`, for example
  `## 3. Receção e registo de faturas`. The app splits the file on lines starting with
  `## ` (two hashes and a space). Text before the first such heading is ignored. The `N.`
  prefix is optional: without it the app numbers sections in order and uses the whole
  heading as the title. Each section body is sent to the model only up to its first
  1,800 characters.
- **How a section is chosen**: the app lowercases the question, strips accents and
  Portuguese/English stopwords, and counts shared words with each section. A word in the
  title scores 3; a word repeated in the body scores up to 3. The best two sections go
  to the model. If no section shares any word with the question, the app answers
  `Não encontrei nada sobre isso no manual interno.` without calling the model.
- **Model**: `--model NAME` (default `qwen3:8b`). Pull the model first.
- **Ollama address**: `--url URL`, default `http://127.0.0.1:11434`, or set the
  `OLLAMA_URL` environment variable. Precedence: `--url` if given, else `OLLAMA_URL`,
  else the default. Accepted hosts are `127.0.0.1`, `localhost`, `::1`,
  `host.docker.internal` and `ollama`; any other address is refused.
- **Automation flags** (window mode): `--ask "question"` asks it automatically shortly
  after the window opens; `--autoclose N` closes the window N seconds after the answer;
  `--marker out.json` writes a JSON file with the window rectangle, question, answer,
  sources, elapsed time and error. `--marker` is not used with `--cli`.
- The system prompt asks for European Portuguese, 1 to 3 sentences, based only on the
  excerpts, ending with `(Manual, secção N)`.

## Privacy & safety

- The only network call is an HTTP POST to the local Ollama `/api/chat` endpoint.
- The HTTP client ignores the system proxy and refuses redirects, so a proxy configured
  on the PC cannot receive the question or the manual excerpts.
- Only loopback hosts and the Docker-local names `ollama` / `host.docker.internal` are
  accepted. A remote URL stops the app at startup (exit code 2).
- Nothing is sent to any cloud service. There are no accounts, API keys or telemetry.
- In Docker, the `ollama` service publishes no ports; it is reachable only on the
  Compose network as `http://ollama:11434`.

## Troubleshooting

| What you see | What to do |
|---|---|
| `ERRO: Não consegui ligar ao Ollama em http://127.0.0.1:11434. A aplicação Ollama está aberta? (...)` (CLI exit 1) | Start Ollama (the desktop app or `ollama serve`) and run again. The window shows `▲ NÃO FOI POSSÍVEL RESPONDER` with the same text. |
| `O Ollama respondeu com erro: model "qwen3:8b" not found` (or similar) | The model is not downloaded: `ollama pull qwen3:8b`, or pass another `--model`. |
| `error: Por privacidade, o endereço do Ollama tem de ser local (...)` at startup, exit 2 | `--url` or `OLLAMA_URL` points outside the PC. Use `http://127.0.0.1:11434`. |
| `O Ollama devolveu uma resposta inválida: ...` or `O modelo não devolveu resposta (...)` | The reply was not valid Ollama JSON or was empty after retries. Check that Ollama is healthy and the model works; the app already retries up to 3 times with a 2 s pause. |
| `Não encontrei nada sobre isso no manual interno.` | Not an error: no section shares a word with the question, or the manual has no `## ` headings. Rephrase or fix the manual. |
| The window does not open | Install Python from python.org with Tcl/Tk, or use `--cli`. |
| Exit code 1 from `--cli` | At least one question returned an error (the error text is printed per question). |

## Good to know

- The model can still make mistakes. It only sees the two selected excerpts and is told
  to cite them, but check the answer against the cited section before relying on it.
- Retrieval is plain keyword matching, not a vector database and not a PDF/DOCX reader.
  The manual must be Markdown with `## ` headings.
- Each question is answered independently; there is no chat history.
- The demo company, staff, contacts and manual are fictional. The demo data is synthetic.
- The app handles one manual and one question at a time; it is not a multi-user server.
- A customized version can be adapted to your own manual structure, language and rules.
