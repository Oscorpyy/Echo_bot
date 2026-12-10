# 🔊 EcoBot — Bot Discord Modulaire (Texte & Vocal)

> Bot Discord Python modulaire basé sur `discord.py` (`v2.7+`) avec support des commandes slash, commandes préfixées, et connexion/lecture audio en salon vocal.

---

## 📁 Architecture du Projet

```text
echo_bot/
├── main.py                  # Point d'entrée exécuté par uv run main.py
├── pyproject.toml           # Métadonnées du projet et dépendances gérées par uv
├── uv.lock                  # Verrouillage exact des dépendances
├── Makefile                 # Gestion du cycle de vie (install, run, stop, restart, logs, clean)
├── .env.example             # Modèle de configuration des variables d'environnement
├── .env                     # Configuration locale secrète (ignorée par git)
├── .gitignore               # Exclusion de .env, .venv, __pycache__, etc.
└── ecobot/
    ├── __init__.py          # Version du package
    ├── config.py            # Chargement .env, intents Discord et permissions requises
    ├── utils.py             # Logging, découpage de messages et détection ffmpeg
    ├── bot.py               # Classe EcoBot, chargement des cogs et gestion des erreurs
    └── cogs/
        ├── __init__.py
        ├── general.py       # Commandes de base (/ping, /info, /echo, !sync)
        └── voice.py         # Commandes vocales (/join, /leave, /play, /stop, /voice)
```

---

## 📦 Prérequis

- **Python** $\ge$ 3.12
- **uv** (gestionnaire de paquets Python) :
  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- **FFmpeg** (requis pour la lecture audio dans les salons vocaux) :
  - Arch Linux : `sudo pacman -S ffmpeg`
  - Ubuntu / Debian : `sudo apt install ffmpeg`
- **GNU Screen** *(optionnel, pour `make run` en tâche de fond)*

---

## 🔑 Configuration Initiale

### 1. Portail Développeur Discord

1. Ouvrez le [Discord Developer Portal](https://discord.com/developers/applications) et créez une application.
2. Dans l'onglet **Bot** :
   - Copiez le token via **Reset Token**.
   - Dans **Privileged Gateway Intents**, activez :
     - ✅ **MESSAGE CONTENT INTENT**
3. Dans **OAuth2 > URL Generator** :
   - Scopes : `bot`, `applications.commands`
   - Permissions texte : `View Channels`, `Send Messages`, `Embed Links`, `Read Message History`
   - Permissions vocales : `Connect`, `Speak`, `Use Voice Activity`, `Use Soundboard`, `Use External Sounds`
4. Ouvrez l'URL générée pour inviter le bot sur votre serveur.

### 2. Fichier `.env`

```bash
cp .env.example .env
```

Variables disponibles :

| Variable | Défaut | Description |
|---|---|---|
| `DISCORD_TOKEN` | *(obligatoire)* | Token du bot Discord |
| `COMMAND_PREFIX` | `!` | Préfixe des commandes texte |
| `LOG_LEVEL` | `INFO` | Niveau de logs (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `GUILD_ID` | *(vide)* | ID de serveur pour synchro slash ciblée (sinon synchro sur tous les serveurs) |
| `FFMPEG_PATH` | `ffmpeg` | Chemin ou nom d'exécutable FFmpeg |
| `VOICE_IDLE_TIMEOUT` | `300` | Délai d'inactivité (secondes) avant déconnexion vocale auto (`0` = désactivé) |
| `TTS_LANG` | `fr` | Langue par défaut pour la synthèse vocale (`/voice`) |
| `VOICE_ANNOUNCE` | `false` | Annoncer dans le chat le texte lu en vocal (`false` par défaut) |

---

## 🛠️ Installation & Lancement

```bash
# Installer les dépendances (dont discord.py[voice] / PyNaCl / davey)
make install

# Lancer en avant-plan (recommandé pour le développement)
uv run main.py

# Ou gérer en arrière-plan via screen (si installé)
make run
make logs
make restart
make stop
```

---

## 💬 Commandes Disponibles

Chaque commande existe en version **slash (`/`)** et **préfixée (`!`)** :

| Commande | Description |
|---|---|
| `/ping` / `!ping` | Affiche la latence WebSocket du bot |
| `/info` / `!info` | Affiche statut, uptime, cogs chargés, état FFmpeg et lien d'invitation |
| `/echo <message>` / `!echo <message>` | Répète le message en toute sécurité (découpé si > 1900 caractères) |
| `!sync` | Force la synchronisation des commandes slash sur le serveur courant |
| `/join` / `!join` | Rejoint votre salon vocal actuel |
| `/leave` / `!leave` | Quitte le salon vocal |
| `/play <source>` / `!play <source>` | Lit un fichier audio local ou une URL via FFmpeg |
| `/stop` / `!stop` | Arrête la lecture audio en cours |
| `/voice [message]` / `!voice [message]` | Prononce le texte en vocal via TTS (auto-join + auto-leave, fonctionne aussi en MP) |
| `/soundboard [nom]` / `!soundboard [nom]` | Lance un son du soundboard Discord par son nom (avec autocomplétion, ou liste les sons) |
