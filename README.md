# Mumble Relay

A Discord bot that joins a Mumble server as a listen-only client and plays everything it hears into a Discord voice channel, live.

The relay is one-way: Mumble to Discord. The bot mutes itself on Mumble and never sends audio back.

## How it works

`bot.py` is a single-file bot built on [discord.py](https://github.com/Rapptz/discord.py) and [pymumble](https://github.com/azlux/pymumble).

1. `/start-relay` connects the bot to a configured Discord voice channel, then opens a Mumble connection with a client certificate.
2. pymumble fires a callback for every decoded sound chunk. Each chunk is wrapped with its speaker and sequence number and pushed onto a thread-safe queue.
3. A custom `AudioMixingStream` is handed to Discord as a PCM audio source. Each time Discord asks for more audio, the stream drains the queue into per-speaker buffers, sums the speakers together, and returns 48 kHz 16-bit stereo.
4. `/stop-relay` disconnects from Mumble and leaves the voice channel.

Details of the audio path:

- **Per-speaker jitter buffering.** A speaker's stream holds back playback until about 100 ms of audio has arrived, so short network gaps don't cause stutter. Short reads are padded with silence.
- **Mixing.** Samples are converted to floats, summed across all active speakers, clamped, and written out as mono duplicated to both stereo channels.
- **Stream expiry.** A speaker's buffer is dropped after 10 seconds of silence.
- **CELT support.** pymumble only decodes Opus. The bot binds the bundled `libcelt0.so` through `ctypes` and registers it as an extra decoder, so older Mumble clients that still send CELT are heard too.
- **No encoder.** pymumble's encoder setup is replaced with a no-op, since the bot never transmits to Mumble.
- **Modern Python TLS.** pymumble calls `ssl.wrap_socket`, which newer Python versions removed. The bot swaps in an `SSLContext`-based replacement.

While the relay runs, the console shows who joined or left the Mumble server and who is currently speaking. The bot's Discord presence shows whether a relay is active.

## Slash commands

| Command | What it does |
| --- | --- |
| `/start-relay short_name` | Joins the voice channel and starts relaying the named Mumble server |
| `/stop-relay` | Stops the relay and leaves the voice channel |
| `/mumble-list-channels` | Lists Mumble channels with their IDs and user counts, busiest first |
| `/mumble-join-channel channel_id` | Moves the bot into a Mumble channel |
| `/mumble-current-channel` | Shows which Mumble channel the bot is in |
| `/mumble-all-users` | Shows how many users are connected to the Mumble server |
| `/add-mumble short_name url port username password` | Saves a Mumble server to `mumble.json` |
| `/remove-mumble short_name` | Removes a saved Mumble server |
| `/add-user user_id` | Adds a Discord user ID to the allowlist in `user_ids.json` |

Starting, stopping, and the list, current-channel and user-count commands only work for Discord user IDs on the allowlist. Replies are ephemeral and delete themselves after 60 seconds. One relay runs at a time.

## Setup

Requirements:

- Linux x86-64 (the bundled `libcelt0.so` is a 64-bit Linux build)
- Python 3 and the Opus library (`libopus`) for Discord voice
- A Discord application with a bot user, invited to your server with voice permissions. The bot requests all gateway intents, so enable the privileged intents in the developer portal.

Install dependencies:

```sh
pip install "discord.py[voice]" pymumble cryptography python-dotenv
```

No secrets live in this repository. Everything sensitive is supplied locally and ignored by git.

1. **Environment.** Copy `.env.example` to `.env` and fill it in, or export the same variables in your shell:

   | Variable | Value |
   | --- | --- |
   | `DISCORD_TOKEN` | Your bot token |
   | `DISCORD_OWNER_ID` | Your Discord user ID |
   | `DISCORD_VOICE_CHANNEL_ID` | The voice channel the relay plays into |

2. **Mumble client certificate.** Generate a self-signed `cert.pem` and `key.pem`, valid for one year:

   ```sh
   python generate_cert.py
   ```

3. **Mumble servers.** Copy `mumble.example.json` to `mumble.json` and edit it. Each key is the short name you pass to `/start-relay`. To start with no servers and add them later with `/add-mumble`, create the file containing `{}`.

4. **Allowlist.** Create `user_ids.json` with one Discord user ID per line (plain text, despite the extension). Put your own ID in it so you can start the relay.

5. **Run.**

   ```sh
   python bot.py
   ```

## Known limitations

- `/add-user`, `/add-mumble`, `/remove-mumble` and `/mumble-join-channel` are not restricted to the allowlist or the owner. Run the bot only in a server where you trust everyone who can use its commands.
- Mumble passwords are stored in plain text in `mumble.json`.
- The Mumble server's TLS certificate is not verified.
- The voice channel is fixed by configuration, and only one relay can run at a time.

## What this demonstrates

- Bridging two real-time voice protocols with different threading models: pymumble's callback thread feeding discord.py's audio thread through a queue
- A custom audio pipeline: per-speaker jitter buffers, sample-level mixing, and PCM format conversion
- Calling a native C library from Python with `ctypes` to add a codec the client library lacks
- Extending third-party libraries at runtime by patching pymumble and the `ssl` module to work on current Python
- A slash-command control surface with persistent server config and an access allowlist
- Generating X.509 client certificates with the `cryptography` library
