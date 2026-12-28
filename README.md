# Hybrid Cognitive-Affective AI Agent (Project J)
A modular Python-based AI agent framework combining **dynamic affective state modeling**, **multilingual communication**, **persistent long-term memory**, and **hybrid cloud/local inference (Edge AI)**.
Originally conceived as a multi-node system (profiles: J, N, V, Cyn), the current architecture focuses on an autonomous cognitive-affective core capable of adapting its personality, emotional stress levels, and behavior in real time based on user interactions and environmental events.
---
## Key Features
- **Dynamic Cognitive-Affective Engine:** Models internal agent states (stress levels, mood, and evolving personality traits) that dynamically shift based on recent events and interaction history, altering response tone and decision-making.
- **Multilingual Dialogue & Short Replies:** Supports structured multilingual responses (including Korean tactical/status short replies with transliteration and Russian translations, alongside primary dialogue languages) with repeat-protection logic.
- **Interactive Knowledge & Skill Acquisition:** Supports on-the-fly topic learning, vocabulary expansion, and custom behavioral response training directly through user dialogue.
- **Persistent Contextual Memory:** Stores long-term episodic memory, learned concepts, and interaction states locally on disk without relying on external cloud databases.
- **Multi-Platform & Gaming Environment Integration:**
  - **Messaging:** Real-time communication, remote control, and telemetry via **Telegram** and **Discord** APIs.
  - **Game Environments:** Autonomous gameplay and event-driven interaction modules for **Minecraft**, **PAYDAY 2**, **Garry's Mod (GMod)**, and **Left 4 Dead 2 (L4D2)**.
  - **OS Interface (Experimental):** Desktop Mate module for direct Windows OS interaction with 3D model support (`.GLB` / `.VRM`) *(currently under active refactoring)*.
- **Hybrid & Offline Inference (Edge AI):** Seamlessly switches between cloud LLM APIs and local offline execution via **Ollama** (`qwen` / local weights) for low-latency, privacy-preserving operation.
---
## Architecture Overview
1. **Cognitive-Affective Core:** Evaluates incoming stimuli, updates internal stress/personality parameters, and injects dynamic state context into the system prompt.
2. **Phrase & Multilingual Layer:** Manages categorized short replies (e.g., `persona_j.py`, `j_phrases.json`, `j_phrases.py`) with anti-repetition selection and multi-language fallback.
3. **Memory & Learning Module:** Manages persistent session logs, user-taught knowledge bases, and semantic context retrieval.
4. **Environment Adapters:** Decoupled I/O interfaces connecting the core engine to messaging platforms (Telegram/Discord), game clients/APIs, and Windows OS hooks.
5. **Inference Layer:** Unified backend router supporting local Ollama endpoints (`http://localhost:11434`) and cloud providers.
6. **Security & Isolation:** Sensitive tokens and environment configurations are strictly isolated in local `.env` files excluded from version control.
---
## Quick Start
1. **Clone the repository and install dependencies:**
   git clone [https://github.com/](https://github.com/)<your-username>/<your-repo-name>.git
   cd <your-repo-name>
   pip install -r requirements.txt
Configure environment variables:
Create a j.env file in the root directory and specify your tokens and local endpoints:
TELEGRAM_BOT_TOKEN=your_telegram_token_here
DISCORD_BOT_TOKEN=your_discord_token_here
OLLAMA_HOST=http://localhost:11434
MODEL_NAME=qwen3.5:9b
Run the agent:
python main.py
Roadmap
[x] Dynamic affective state machine (stress & adaptive personality modeling).
[x] Multilingual short-reply support (Korean / Russian / English).
[x] Multi-platform integration (Telegram, Discord) and game environment adapters (Minecraft, PAYDAY 2, GMod, L4D2).
[ ] Desktop Mate Stability: Refactoring Windows OS overlay, .GLB/.VRM rendering, and system interaction hooks.
[ ] Multi-Node Delegation: Autonomous task routing between J and N agent profiles in strict offline mode.
[ ] Low-Latency Voice Pipeline: Real-time speech-to-speech interface for gaming and desktop interaction.
