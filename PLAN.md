# PLAN.md — Sarvam Dynamic Island Autonomous Agent (`sarvam-island-agent`)

## 1. The Goal
Build an always-available, Indian-language voice agent that lives inside a **Dynamic Island notch** at the top of an Ubuntu desktop. You wake it by voice (or hotkey), speak naturally in Telugu/Hindi/English code-mix, and it **executes real system and browser tasks**—then speaks back a short confirmation.

- **Hackathon:** Sarvam Year-End Hackathon (Dec 25–30, 2026)
- **Track:** **Resolution 05 · Stop Procrastinating** (*"Build an agent that gets everyday tasks done for you"*)
- **Core Rule:** Ship one rock-solid autonomous voice agent. No multi-track bloat.

---

## 2. How the System Works (End-to-End Flow)

```text
[Wake Word: "Hey Jarvis" / Hotkey: Alt+Space]
                    │
                    ▼
   [Ubuntu Dynamic Island → LISTENING]
                    │ (Mic + VAD, <25s clip)
                    ▼
   [Sarvam Product #1: Saaras v4 (codemix STT)]
                    │ (Transcript)
                    ▼
   [Ubuntu Dynamic Island → THINKING]
                    │
                    ▼
   [OpenClaw Harness + Sarvam Product #2: Sarvam 105B]
          │                                │
    (Tier 1: Fast CLI, 1–2s)         (Tier 2: Visual GUI Only)
          │                                │
          ▼                                ▼
   fast_actions.py                  DeskDive MCP Server
   - play_youtube(query)            - desktop_observe (Vision model)
   - open_app(name)                 - desktop_act (Click/Type)
   - run_safe_command(cmd)          - session_stop (Kill switch)
          │                                │
          └───────────────┬────────────────┘
                          ▼
   [Ubuntu Dynamic Island → SPEAKING]
                          │ (Concise 1–2 sentence reply)
                          ▼
   [Sarvam Product #3: Bulbul Fast TTS → Speaker]
                          │
                          ▼
   [Ubuntu Dynamic Island → IDLE]

```

---

## 3. Locked Tech Stack (Do NOT Swap Mid-Sprint)

| Layer | Choice | Why |
| --- | --- | --- |
| **STT (Sarvam #1)** | `Saaras` (`saaras:v4`, `mode="codemix"`) | Handles natural Telugu/Hindi/English mixed speech cleanly |
| **LLM Brain (Sarvam #2)** | `Sarvam 105B` (`sarvam-105b`) | Tool calling + fast reasoning via official `sarvamai` SDK |
| **TTS (Sarvam #3)** | `Bulbul` (latest fast model) | Low-latency Indian-language voice responses |
| **Agent Harness** | `openclaw/openclaw` + `sarvamai/openclaw-sarvam-provider` | Official Sarvam provider plugin; avoids header/auth bugs |
| **GUI Control (Tier 2)** | `lymvista/DeskDive` via `deskdive mcp` | Visual screen clicking/typing only when CLI cannot do it |
| **Vision for DeskDive** | Sarvam Token Factory Vision OR local Ollama (`qwen2.5vl:7b`) | `sarvam-105b` is text-only; DeskDive needs vision for screenshots |
| **Dynamic Island UI** | `HIMURAw/gnome-dynamic-island` (`dynada` CLI) | Native frosted-glass GNOME notch (PyQt6 pill fallback if GNOME version mismatches) |
| **Wake Word** | `dscripka/openWakeWord` (`hey_jarvis`) + Global Hotkey | Pre-trained 2-word wake model avoids false triggers; hotkey guarantees demo reliability |

---

## 4. Target Project Structure

```text
sarvam-island-agent/
├── PLAN.md                   # This file (single source of truth)
├── README.md                 # Hackathon pitch, architecture diagram, setup steps
├── .env.example              # SARVAM_API_KEY= (never commit real .env)
├── .gitignore
├── requirements.txt
├── app.py                    # Unified entry point + --demo-check + Esc kill switch
├── test_voice_loop.py        # Day 1 standalone voice test (Saaras -> 105B -> Bulbul)
├── core/
│   ├── sarvam_voice.py       # Saaras STT, Sarvam 105B chat, Bulbul TTS wrappers
│   ├── agent_bridge.py       # Connects voice transcripts <-> OpenClaw <-> TTS summary
│   └── wake_word.py          # openWakeWord ("hey_jarvis") + global hotkey listener
├── skills/
│   └── fast_actions.py       # play_youtube, open_app, run_safe_command (Tier 1 tools)
└── ui/
    ├── island_controller.py  # State machine: idle / listening / thinking / executing / speaking
    └── island_overlay.py     # PyQt6 top-center pill fallback (only if GNOME extension fails)

```

---

## 5. Non-Negotiable Rules & Cuts (What We Are NOT Building)

* **No Hermes / No OpenMausBot / No Skyvern:** One harness (OpenClaw) + one GUI MCP (DeskDive). Mixing frameworks causes demo-day crashes.
* **No single-syllable wake words (`doom`, `max`):** Too many false triggers. Use `hey_jarvis` + hotkey.
* **No mouse-clicking YouTube:** Always use `play_youtube` CLI/URL launcher first. DeskDive is strictly for tasks that actually need visual GUI interaction.
* **X11 vs. Wayland Watchout:** DeskDive's confirmation prompts fail on native Wayland. Run DeskDive with `--session x11` (or test under an X11 session) and never rely on it for simple terminal/browser tasks.
* **Credit Discipline (1,000 Credits):** Keep test clips under 10 seconds, use `reasoning_effort="none"` for voice replies, and use local Ollama for DeskDive vision if Token Factory burns credits fast.

---

## 6. 5-Day Execution Plan (Mapped to Master Prompts & 100 Leaderboard Points)

| Day | Prompt | Deliverable to Commit & Push | Leaderboard Impact |
| --- | --- | --- | --- |
| **Day 1 (Dec 25)** | **Prompt 1** | Public repo + `.env` + working `Saaras -> 105B -> Bulbul` voice loop (`test_voice_loop.py`) | Started stage + Day 1 streak + 3 Sarvam products wired |
| **Day 2 (Dec 26)** | **Prompt 2** | OpenClaw + official Sarvam provider + `fast_actions.py` (`play_youtube`, `open_app`, safe shell) + `agent_bridge.py` | Day 2 streak + Social Post #1 (`@SarvamAI` `@SarvamForDevs` `#SarvamYearEndHackathon`) |
| **Day 3 (Dec 27)** | **Prompt 3** | DeskDive binary + `deskdive mcp` wired to OpenClaw with strict CLI-first routing rule | Day 3 streak + Building stage update (15 pts) |
| **Day 4 (Dec 28)** | **Prompt 4** | Dynamic Island UI (`gnome-dynamic-island` / PyQt6 fallback) + `openWakeWord` + hotkey + unified `app.py` | Day 4 streak + Social Post #2 (demo clip) + Product Feedback form (+10 pts) |
| **Day 5 (Dec 29)** | **Prompt 5** | `Esc` kill switch + `--demo-check` + polished `README.md` + final 2-min demo video + submit early before Dec 30 cutoff | Day 5 streak + Shipped stage (25 pts) = **100/100 Leaderboard** |

---

## 7. Demo Scenarios to Prove It Works on Camera

1. **Code-Mix Fast Action (Tier 1):** *"Hey Jarvis, YouTube lo ee roju best Telugu songs play chey"* $\rightarrow$ Island shows transcript, opens top video in ~2s, speaks confirmation in Telugu-English.
2. **System / Dev Task (Tier 1):** *"Check my GPU status and disk space"* $\rightarrow$ Runs safe terminal command via OpenClaw, reads back a crisp 1-sentence summary.
3. **Visual Screen Task (Tier 2 - DeskDive):** *"Look at my open notes app and add three focus tasks for tonight"* $\rightarrow$ DeskDive observes screen, types tasks, confirms verbally.
