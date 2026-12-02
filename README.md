# Mumble Relay

**A Mumble-to-Discord voice bridge.** A Discord bot joins a Mumble server as a listen-only client and streams everything it hears into a Discord voice channel, live.

![Python](https://img.shields.io/badge/python-3-3776AB?logo=python&logoColor=white)
![discord.py](https://img.shields.io/badge/discord.py-voice-5865F2?logo=discord&logoColor=white)
![Mumble](https://img.shields.io/badge/Mumble-pymumble-1C1C1C)
![Platform](https://img.shields.io/badge/platform-Linux%20x86--64-lightgrey?logo=linux&logoColor=white)

```
┌──────────────┐   Opus / CELT    ┌──────────────────────┐   48 kHz PCM    ┌─────────────────┐
│ Mumble server│ ───────────────▶ │  Mumble Relay bridge │ ──────────────▶ │ Discord voice   │
│  (speakers)  │                  │  decode · buffer ·   │                 │ channel         │
└──────────────┘                  │  mix                 │                 └─────────────────┘
                                  └──────────────────────┘
```

The bridge is one-way, Mumble to Discord. It mutes itself on Mumble and never sends audio back. You control it from Discord with slash commands such as `/start-relay` and `/stop-relay`.

## Contents

- [Features](#features)
- [How the bridge works](#how-the-bridge-works)
- [Slash commands](#slash-commands)
- [Setup](#setup)
- [Security notes and limitations](#security-notes-and-limitations)
- [What this demonstrates](#what-this-demonstrates)

## Features

- **Live audio bridging.** Mumble voice plays in Discord with only a short buffering delay.
- **Multi-speaker mixing.** Several Mumble users can talk at once and are mixed into a single Discord stream.
- **Jitter buffering.** Each speaker gets their own buffer, which smooths over network hiccups.
- **Legacy client support.** Decodes CELT as well as Opus, so older Mumble clients are heard too.
- **Discord control.** Start, stop and steer the bridge with slash commands, with an allowlist that controls who can start it.
- **Multiple saved servers.** Keep several Mumble servers in config and pick one by short name.
- **Live console view.** The terminal shows who joins, leaves and is speaking. The bot's Discord status shows whether a bridge is active.

## How the bridge works

`bot.py` is a single-file bot built on [discord.py](https://github.com/Rapptz/discord.py) and [pymumble](https://github.com/azlux/pymumble).

1. `/start-relay` joins the configured Discord voice channel, then connects to Mumble with a client certificate.
2. pymumble fires a callback for every decoded sound chunk. Each chunk is tagged with its speaker and sequence number and pushed onto a thread-safe queue.
3. A custom `AudioMixingStream` is handed to Discord as a PCM audio source. Each time Discord asks for more audio, the stream moves queued chunks into per-speaker buffers, mixes the speakers together and returns 48 kHz 16-bit stereo.
4. `/stop-relay` disconnects from Mumble and leaves the voice channel.

### The audio path

| Stage | What happens |
| --- | --- |
| **Jitter buffering** | A speaker's playback waits until about 100 ms of audio has arrived, so short network gaps don't cause stutter. Short reads are padded with silence. |
| **Mixing** | Samples are converted to floats, summed across all active speakers, clamped, and written as mono duplicated to both stereo channels. |
| **Stream expiry** | A speaker's buffer is dropped after 10 seconds of silence. |
| **CELT decoding** | pymumble only decodes Opus. The bot loads the bundled `libcelt0.so` through `ctypes` and registers it as an extra decoder. |
| **No encoder** | pymumble's encoder setup is replaced with a no-op, since the bridge never transmits to Mumble. |
| **Modern TLS** | pymumble calls `ssl.wrap_socket`, which newer Python versions removed. The bot swaps in a replacement built on `SSLContext`. |

## Slash commands

**Bridge control**

| Command | What it does |
| --- | --- |
| `/start-relay short_name` | Joins the voice channel and starts bridging the named Mumble server |
| `/stop-relay` | Stops the bridge and leaves the voice channel |

**Mumble navigation** (while a bridge is running)

| Command | What it does |
| --- | --- |
| `/mumble-list-channels` | Lists the busiest Mumble channels with their IDs and user counts |
| `/mumble-join-channel channel_id` | Moves the bot into a Mumble channel |
| `/mumble-current-channel` | Shows which Mumble channel the bot is in |
| `/mumble-all-users` | Shows how many users are connected to the Mumble server |

**Configuration**

| Command | What it does |
| --- | --- |
| `/add-mumble short_name url port username password` | Saves a Mumble server to `mumble.json` |
| `/remove-mumble short_name` | Removes a saved Mumble server |
| `/add-user user_id` | Adds a Discord user ID to the allowlist in `user_ids.json` |

Starting and stopping the bridge, and the list, current-channel and user-count commands, only work for Discord user IDs on the allowlist. Replies are visible only to you and delete themselves after 60 seconds. One bridge runs at a time.

## Setup

### Requirements

- Linux x86-64. The bundled `libcelt0.so` is a 64-bit Linux build.
- Python 3 and the Opus library (`libopus`) for Discord voice.
- A Discord application with a bot user, invited to your server with voice permissions. The bot requests all gateway intents, so enable the privileged intents in the developer portal.

### Install

```sh
git clone https://github.com/jacob-dash/Mumble-Relay.git
cd Mumble-Relay
pip install "discord.py[voice]" pymumble cryptography python-dotenv
```

### Configure

No secrets live in this repository. Everything sensitive is kept in local files that git ignores.

1. **Environment.** Copy `.env.example` to `.env` and fill it in, or export the same variables in your shell:

   | Variable | Value |
   | --- | --- |
   | `DISCORD_TOKEN` | Your bot token |
   | `DISCORD_OWNER_ID` | Your Discord user ID |
   | `DISCORD_VOICE_CHANNEL_ID` | The voice channel the bridge plays into |

2. **Mumble client certificate.** Generate a self-signed `cert.pem` and `key.pem`, valid for one year:

   ```sh
   python generate_cert.py
   ```

3. **Mumble servers.** Copy `mumble.example.json` to `mumble.json` and edit it. Each key is the short name you pass to `/start-relay`:

   ```json
   {
     "example": {
       "url": "mumble.example.com",
       "port": 64738,
       "username": "relay-bot",
       "password": "change-me"
     }
   }
   ```

   To start with no servers and add them later with `/add-mumble`, create the file containing `{}`.

4. **Allowlist.** Create `user_ids.json` with one Discord user ID per line. It is plain text, despite the extension. Add your own ID so you can start the bridge.

### Run

```sh
python bot.py
```

Once the bot logs in and syncs its commands, run `/start-relay <short_name>` in Discord.

## Security notes and limitations

- `/add-user`, `/add-mumble`, `/remove-mumble` and `/mumble-join-channel` are not limited to the allowlist or the owner. Run the bot only in a server where you trust everyone who can use its commands.
- Mumble passwords are stored in plain text in `mumble.json`.
- The Mumble server's TLS certificate is not verified.
- The voice channel is set in configuration, and only one bridge can run at a time.
- Audio flows one way only, Mumble to Discord.

## What this demonstrates

- Bridging two real-time voice protocols with different threading models: pymumble's callback thread feeds discord.py's audio thread through a queue.
- A custom audio pipeline with per-speaker jitter buffers, sample-level mixing and PCM format conversion.
- Calling a native C library from Python with `ctypes` to add a codec the client library lacks.
- Patching pymumble and Python's `ssl` module at runtime so they work on current Python.
- A slash-command control surface with saved server config and an access allowlist.
- Generating X.509 client certificates with the `cryptography` library.
