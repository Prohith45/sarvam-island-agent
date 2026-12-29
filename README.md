# Sarvam Island

An Ubuntu voice agent that turns Telugu, Hindi, and English code-mixed speech into local actions, then tells you what got done.

**Sarvam Year-End Hackathon · Resolution 05: Stop Procrastinating**

## Architecture

```text
Hey Jarvis / Alt+Space / click pill
                 |
       PyQt6 mic + Saaras v4
                 |
         Tier 0 match? ------ yes --> native Ubuntu shortcut
                 |                            |
                 no                           |
                 v                            |
       Warm OpenClaw + Sarvam 105B            |
          |                  |                |
  Tier 1 productivity     Tier 2 observation      |
  CLI and Chrome CDP      DeskDive MCP        |
          |               + Gemma 4          |
          +------------------+----------------+
                             |
                   Bulbul v4 Flash + pill
```

Tier 0 handles simple commands such as “volume down,” “battery status,” and “open ChatGPT” without an LLM call. Tier 1 opens sites and apps, runs read-only diagnostics, and manages notes, deadlines, focus timers, and Gmail drafts. The [Chrome CDP tools](skills/browser_actions.py) control YouTube, navigate Gmail folders, draft WhatsApp messages or send them on explicit request, and click visible labels in the active tab. Tier 2 uses DeskDive and Gemma 4 for screen observation.

## Sarvam AI products used

| Product | Job | Code |
| --- | --- | --- |
| Saaras v4 | Microphone transcription in code-mix or a selected language | [core/sarvam_voice.py](core/sarvam_voice.py) |
| Sarvam 105B | Tier 1 and Tier 2 tool selection through Sarvam’s official OpenClaw provider | [core/agent_bridge.py](core/agent_bridge.py), [openclaw/setup.sh](openclaw/setup.sh) |
| Bulbul v4 Flash | Short spoken responses and interruptible playback | [core/sarvam_voice.py](core/sarvam_voice.py) |
| Sarvam Token Factory, Gemma 4 | Visual descriptions for DeskDive | [openclaw/setup.sh](openclaw/setup.sh), [openclaw/fast-actions/index.js](openclaw/fast-actions/index.js) |

## 11 Indian languages

Click the badge or right-click the pill to select a language. The default **Auto** mode detects the spoken language and transcribes code-mix. Use `--language te-IN` to select one on launch.

| Code | Language | Example voice request |
| --- | --- | --- |
| `en-IN` | English | Hey Jarvis, open my budget file. |
| `hi-IN` | Hindi | Gmail खोलो और एक draft बनाओ। |
| `te-IN` | Telugu | నా study notes చదువు. |
| `ta-IN` | Tamil | 25 minutesக்கு focus timer வை. |
| `kn-IN` | Kannada | ನನ್ನ deadlines ತೋರಿಸು. |
| `ml-IN` | Malayalam | Downloadsൽ ഉള്ള invoice തുറക്കൂ. |
| `bn-IN` | Bengali | আমার শেষ তিনটা notes পড়ে শোনাও। |
| `mr-IN` | Marathi | १० मिनिटांचा timer लाव. |
| `gu-IN` | Gujarati | મારો project report શોધી આપ. |
| `pa-IN` | Punjabi | ਮੇਰੇ study session ਲਈ timer ਲਾ। |
| `od-IN` | Odia | ଆଜିର deadline ଗୁଡ଼ିକ କୁହ। |

## Ubuntu setup

Use Ubuntu 24.04 or newer with GNOME, a microphone, and speakers. Install Google Chrome for browser actions. The Python Playwright package connects to the installed Chrome, so you can skip browser downloads.

```bash
sudo apt update
sudo apt install python3-venv libportaudio2 libsndfile1 libxcb-cursor0 libgtk-3-bin \
  pipewire-bin wireplumber xdg-utils libnotify-bin brightnessctl playerctl curl

python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt pytest
test -f .env || install -m 600 .env.example .env
${EDITOR:-nano} .env
```

Set `SARVAM_API_KEY` in `.env`. If OpenClaw is missing, install the CLI with its official installer. The project configures its own loopback gateway and installs the Sarvam provider during setup. [OpenClaw installation](https://docs.openclaw.ai/install)

```bash
curl -fsSL https://openclaw.ai/install.sh | bash -s -- --no-onboard
openclaw --version
```

Install DeskDive for visual tasks using the official Linux x86_64 release and verify the archive before extracting it. [DeskDive releases](https://github.com/lymvista/DeskDive/releases/tag/v0.5.2)

```bash
(
  set -e
  deskdive_tmp="$(mktemp -d)"
  trap 'rm -rf -- "$deskdive_tmp"' EXIT
  cd "$deskdive_tmp"
  release=https://github.com/lymvista/DeskDive/releases/download/v0.5.2
  archive=deskdive-x86_64-unknown-linux-gnu.tar.gz
  curl -fLsS -O "$release/SHA256SUMS"
  curl -fLsS -O "$release/$archive"
  sha256sum --check --ignore-missing SHA256SUMS
  tar -xzf "$archive"
  install -Dm755 "$(find . -type f -name deskdive -print -quit)" "$HOME/.local/bin/deskdive"
)
export PATH="$HOME/.local/bin:$PATH"
deskdive self-check
deskdive doctor --json
```

Run the app from the repository root. It reuses a healthy project gateway or starts one on launch. It unmutes a muted microphone or raises an input below 80% to 90% when PipeWire is available.

```bash
.venv/bin/python app.py
```

For preflight without opening the pill, start the gateway in one terminal and run the check in another.

```bash
bash openclaw/setup.sh --gateway
```

```bash
.venv/bin/python app.py --demo-check
.venv/bin/python app.py --no-wake --text "Check my GPU status and disk space"
```

If the wake-word packages are unavailable for your Python version, use **Alt+Space** or click the pill. Browser actions use Chrome CDP on X11 and Wayland. On native GNOME Wayland, DeskDive screen observation uses the ScreenCast portal and can reuse an approved selection. [DeskDive Wayland documentation](https://github.com/lymvista/DeskDive/blob/main/docs/wayland.md)

## Dynamic Island UI

- At idle, the pill shows now playing or the local clock. Click its body or chevron for media controls, Vijayawada weather, the next local deadline or focus countdown, and one-click Chrome, YouTube, Gmail, Focus, and Speak buttons.
- Media uses MPRIS through `playerctl` or `gdbus`. Focus starts a 25-minute local timer and can be ended from the tray. The microphone and Alt+Space still control voice, which takes over the pill during an active turn. [MPRIS specification](https://specifications.freedesktop.org/mpris/latest/Player_Interface.html) · [Open-Meteo](https://open-meteo.com/en/docs)

## Safety and local data

- Chrome CDP binds to loopback port 9222 and uses the separate `~/.config/sarvam-chrome-profile`. Sign in to Gmail or link WhatsApp Web inside that profile. Close the dedicated Chrome window when you want to stop CDP access. [Chrome remote debugging](https://developer.chrome.com/blog/remote-debugging-port)
- WhatsApp drafts are the default. The named WhatsApp tool sends only when the user explicitly requests a send to the specified contact. Use Chrome directly to review and submit other consequential actions.

- **Esc** or the **■** button stops the active turn. A visual stop goes through DeskDive’s local owner and halts its session. After a visual stop, run `deskdive session resume` in the same desktop session when you are ready to resume. If the owner process has exited, run `bash openclaw/setup.sh` to restart it. [DeskDive CLI and MCP controls](https://github.com/lymvista/DeskDive/blob/main/docs/cli-and-tui.md)
- Desktop shortcuts use fixed argument arrays. OpenClaw’s generic shell is disabled and the diagnostic tool only accepts allowlisted read-only commands. DeskDive exposes only screen observation to the agent.
- Notes and deadlines stay in `~/SarvamIslandData`. Gmail compose opens for review and sending by the user. A focus session can open YouTube search results when asked, leaving playback to the user.
- Setup preserves an existing DeskDive vision configuration. New installations use Token Factory’s Gemma 4 with the key read from the environment. Visual requests can send screenshots to the configured vision backend.

## Verification

```bash
.venv/bin/pytest
.venv/bin/python test_agent_bridge.py
.venv/bin/python app.py --demo-check
```
