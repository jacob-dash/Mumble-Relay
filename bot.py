import discord
from discord.ext import commands
from discord.ext import tasks
import io
import logging
import os
import json
from time import sleep
import logging
import pymumble_py3 as pymumble
import queue
import struct
import time
from collections import deque
import ssl

# Optionally load settings from a local .env file (never committed)
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Fix for ssl.wrap_socket deprecation in newer Python versions
def create_ssl_context_wrapper(std_sock, certfile=None, keyfile=None, ssl_version=None):
    """
    Modern replacement for deprecated ssl.wrap_socket
    """
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    
    if certfile and keyfile:
        context.load_cert_chain(certfile, keyfile)
    
    return context.wrap_socket(std_sock, server_hostname=None)

# Monkey patch ssl.wrap_socket to use modern SSL context
ssl.wrap_socket = create_ssl_context_wrapper

intents = discord.Intents.all()
bot = commands.Bot(command_prefix='!', intents=intents, owner_id=int(os.environ["DISCORD_OWNER_ID"]))

handler = logging.FileHandler(filename='discord.log', encoding='utf-8', mode='w')

class bcolors:
    HEADER = '\033[95m'
    OKBLUE = '\033[94m'
    OKCYAN = '\033[96m'
    OKGREEN = '\033[92m'
    WARNING = '\033[93m'
    FAIL = '\033[91m'
    ENDC = '\033[0m'
    BOLD = '\033[1m'
    UNDERLINE = '\033[4m'


## Set Of Global Variables
relayRunning = False
Relaying = ""
mumble_instance = None
voice_channel = int(os.environ["DISCORD_VOICE_CHANNEL_ID"])
bot_token = os.environ["DISCORD_TOKEN"]
active_speakers = {}  # Dictionary to track who is currently speaking
last_speaker_update = 0  # Track when we last updated the speaker list
##########################

def sample_to_float(value):
    return max(value / 32767.0, -1.0)

def unpacked_sample_to_float(value):
    return sample_to_float(value[0])

def float_to_sample(value):
    return (int)(max(-1.0, min(1.0, value)) * 32767)

def float_to_stereo_sample_bytes(value):
    s16_value = float_to_sample(value)
    return struct.pack("<hh", s16_value, s16_value)

# By how much to delay buffer waiting for more data if necessary
#
BUFFERING_DELAY = 0.1

# Sampling frequency used by mumble/discord
#
SAMPLING_FREQUENCY = 48000


# Replace the encoder creation with no-op. We are
# not planning to send any sound out anyway.

def no_encoder(self):
    return ()

pymumble.soundoutput.SoundOutput.create_encoder = no_encoder

# Decoder binding.

import ctypes
libname = "./libcelt0.so"
libcelt = ctypes.CDLL(libname)

# Avoid incorrect automatic detection of return types

libcelt.celt_mode_create.restype = ctypes.POINTER(ctypes.c_void_p)
libcelt.celt_decoder_create.restype = ctypes.POINTER(ctypes.c_void_p)

SAMPLE_RATE = 48000

class CELTDecoder:
    def __init__(self):
        self.mode = libcelt.celt_mode_create(SAMPLE_RATE, SAMPLE_RATE // 100, None)
        self.decoder = libcelt.celt_decoder_create(self.mode, 1, None)

    def __del__(self):
        if self.decoder:
            libcelt.celt_decoder_destroy(self.decoder)
        if self.mode:
            libcelt.celt_mode_destroy(self.mode)

    def decode(self, encoded_data, read_size):
        input_buffer = ctypes.create_string_buffer(encoded_data)
        pcm_output = ctypes.create_string_buffer(2 * (SAMPLE_RATE // 100))
        libcelt.celt_decode(self.decoder, input_buffer, len(encoded_data), pcm_output)
        return pcm_output.raw

# Add our custom decoder to the SoundQueue self.decoders

original_sound_queue_init = pymumble.soundqueue.SoundQueue.__init__

def custom_sound_queue_init(self, mumble_object):
    original_sound_queue_init(self, mumble_object)
    self.decoders[pymumble.constants.PYMUMBLE_AUDIO_TYPE_CELT_ALPHA] = CELTDecoder()

pymumble.soundqueue.SoundQueue.__init__ = custom_sound_queue_init


# Information about a single voice packet from a single user
#
class UserVoicePacket:
    def __init__(self, user, sequence, pcm):
        self._user = user
        self._sequence = sequence
        self._pcm_bytes = pcm
        self._byte_stream = io.BytesIO(self._pcm_bytes)

    def user(self):
        return self._user

    def bytes(self):
        return self._pcm_bytes

    def byte_count(self):
        return len(self._pcm_bytes)

    def read_bytes(self, count):
        return self._byte_stream.read(count)

    def is_done(self):
        return (self._byte_stream.tell() == self.byte_count())

    def sequence(self):
        return self._sequence

# Stream of voice packets from a single user
#
class UserVoiceStream:
    def __init__(self, user):
        self._user = user
        self._packet_queue = deque()
        self._current_packet = None
        self._bytes_queued = 0
        self._last_seen_time = time.time()
        self._initial_buffering = False

    def add_packet(self, packet):
        if self.is_empty():
            self._initial_buffering = True

        self._last_seen_time = time.time()
        self._last_known_sequence = packet.sequence()
        self._bytes_queued += packet.byte_count()
        self._packet_queue.append(packet)

        if self._bytes_queued > (int)(SAMPLING_FREQUENCY * BUFFERING_DELAY * 2):
            self._initial_buffering = False

    def is_empty(self):
        return (self._bytes_queued == 0)

    def is_too_old(self):
        return (time.time() - self._last_seen_time) > 10.0

    def is_buffering(self):
        return self._initial_buffering

    # Read specified number of float samples.
    #
    # If there are no data at all, it will return None. Otherwise
    # it will padd the available data with zero samples.
    #
    def read_samples(self, sample_count):
        if self.is_buffering():
            return None

        byte_count = sample_count * 2
        bytes = self.__read_zero_padded_bytes(byte_count)
        if not bytes:
            return None
        return list(map(unpacked_sample_to_float, struct.iter_unpack("<h", bytes)))

    # Reads specified number of bytes.
    #
    # If there are no data at all, it will return None. Otherwise
    # it will pad the available data with zeroes
    #
    def __read_zero_padded_bytes(self, count):

        # Retrieve as much bytes as possible.

        result = self.__read_bytes(count)
        if (not result) or (len(result) == count):
            return result

        # Apply zero padding.

        return result + b'\x00' * (count - len(result))

    # Read as many bytes as possible up to specified count
    #
    # If there are no data, it will return None. Otherwise
    # it will return as many bytes as available
    #
    def __read_bytes(self, count):
        if self.is_empty():
            return None

        # Hopefully we have enough data in a single packet.

        result = self.__read_from_single_packet(count)
        if (not result) or (len(result) == count):
            return result

        while len(result) < count:
            bytes_needed = count - len(result)
            more_data = self.__read_from_single_packet(bytes_needed)
            if not more_data:
                return result

            result = result + more_data

        return result

    # Reads at most specified number of bytes from a single packet
    #
    # If there are no data, it will return None. Otherwise
    # it will return at least one byte and at most count bytes
    #
    def __read_from_single_packet(self, count):
        if self._current_packet is None:
            try:
                self._current_packet = self._packet_queue.popleft()
            except IndexError:
                return None

        # Read mas many bytes as available in that packet.
        # We never queue empty packet so at least one byte
        # will be returned.

        data = self._current_packet.read_bytes(count)
        self._bytes_queued -= len(data)
        if self._current_packet.is_done():
            self._current_packet = None
        return data

class AudioMixingStream(io.BufferedIOBase):
    def __init__(self):
        self._packet_queue = queue.Queue()
        self._user_streams = {}
        self._stop_requested = False

    def read(self, count):

        # Process all packets we got in the meantime.

        self.__apply_packet_queue(False)
        self.__expire_old_streams()
        
        # If we are asked to stop, ignore anything left in the streams.
        
        if self._stop_requested:
            return None

        # The caller wants s16 stereo bytes, mix matching number of mumble samples.

        sample_count = count // (2 * 2)
        combined_float_samples = self.__mix_streams(sample_count)
        return b''.join(list(map(float_to_stereo_sample_bytes, combined_float_samples)))

    # Append packet to the queue.
    #
    def queue_packet(self, packet):
        if packet.byte_count() > 0:
            self._packet_queue.put(packet)

    # Append stop request to the queue.
    #
    def queue_stop(self):
        self._packet_queue.put(None)

    # Is there at least one stream with some data which is not buffering?
     #
    def __exists_stream_with_available_data(self):
        for stream in self._user_streams.values():
            if not (stream.is_empty() or stream.is_buffering()):
                return True
        return False

    # Combines sample_count samples from non-empty streams
    #
    def __mix_streams(self, sample_count):
        combined_samples = [0.0] * sample_count

        for stream in self._user_streams.values():
            samples = stream.read_samples(sample_count)
            if not samples:
                continue

            for i in range(sample_count):
                combined_samples[i] += samples[i]

        return combined_samples

    # Applies queued packets to the user streams.
    #
    def __apply_packet_queue(self, wait_for_first):
        try:
            while True:
                # After stop is requested, just drain the queue.

                if self._stop_requested:
                    self._packet_queue.get_nowait()
                    return

                # Wait for the first packet if requested.

                if wait_for_first and not self._stop_requested:
                    packet = self._packet_queue.get()
                    wait_for_first = False
                else:
                    packet = self._packet_queue.get_nowait()

                # Empty packet indicates stop.

                if not packet:
                    self._stop_requested = True
                    continue

                # Insert it into proper stream.

                user_stream = self._user_streams.get(packet.user(), None)
                if not user_stream:
                    user_stream = UserVoiceStream(packet.user())
                    self._user_streams[packet.user()] = user_stream

                user_stream.add_packet(packet)

        except queue.Empty:
            pass

    # Removes streams which did not receive any recent message
    #
    def __expire_old_streams(self):
        expired_streams = []
        for user, stream in self._user_streams.items():
            if stream.is_too_old():
                expired_streams.append(user)

        for user in expired_streams:
            del self._user_streams[user]

def setRunning (state):
    global relayRunning
    relayRunning = state

def setRelaying(relaying2):
    global Relaying
    if relaying2 == None:
        Relaying = ""
        return
    Relaying += relaying2
    return

def update_speaker_display():
    """Update the console display with current speakers"""
    global last_speaker_update, active_speakers
    
    current_time = time.time()
    
    # Clean up speakers who haven't spoken recently (older than 2 seconds)
    expired_speakers = []
    for user_id, last_activity in active_speakers.items():
        if current_time - last_activity > 2.0:
            expired_speakers.append(user_id)
    
    for user_id in expired_speakers:
        del active_speakers[user_id]
    
    # Only update display every 0.5 seconds to avoid spam
    if current_time - last_speaker_update > 0.5:
        if active_speakers:
            speaker_names = []
            if mumble_instance and mumble_instance.mumble:
                for user_id in active_speakers.keys():
                    # Try to get the user name from mumble instance
                    try:
                        for mumble_user in mumble_instance.mumble.users.values():
                            if mumble_user['user_id'] == user_id:
                                speaker_names.append(mumble_user['name'])
                                break
                        else:
                            speaker_names.append(f"User_{user_id}")
                    except:
                        speaker_names.append(f"User_{user_id}")
            else:
                speaker_names = [f"User_{user_id}" for user_id in active_speakers.keys()]
            
            print(f"{bcolors.OKCYAN}🎤 Currently Speaking: {', '.join(speaker_names)}{bcolors.ENDC}")
        else:
            print(f"{bcolors.WARNING}🔇 No one speaking{bcolors.ENDC}")
        
        last_speaker_update = current_time

def add_speaker(user_id):
    """Add a user to the active speakers list"""
    global active_speakers
    active_speakers[user_id] = time.time()
    update_speaker_display()

class Mumble:

    def __init__(self, channel, server, username, password, port, certfile="cert.pem", keyfile="key.pem"):
        
        self.mumble = pymumble.Mumble(server, username, password=password, port=port, certfile=certfile, keyfile=keyfile)
        self.mumble.set_receive_sound(1)  # we want to receive sound
        self.mumble.start()
        self.mumble.is_ready()
        self.mixing_stream = AudioMixingStream()
        self.pcm_stream = discord.PCMAudio(self.mixing_stream)
        self.channel = channel
        self.voice_client = discord.utils.get(bot.voice_clients, channel=self.channel)        
        self.voice_client.play(self.pcm_stream)

    def on_user_state_change(self, user, soundchunk):
        def state(state):
            if state == 0:
                return "Shouting"
            elif state == 1:
                return "Whispering"
            else:
                return "Unknown"

        # Add user to active speakers when they send audio
        add_speaker(user['user_id'])
        
        packet = UserVoicePacket(user['user_id'], soundchunk.sequence, soundchunk.pcm)
        self.mixing_stream.queue_packet(packet)
                         
    def get_current_channel(self):
        return self.mumble.my_channel()

    def on_user_created(self, user):
        self.voice_client = discord.utils.get(bot.voice_clients, channel=self.channel)
        print(f"{bcolors.OKGREEN}✅ User joined Mumble: {user['name']} (ID: {user['user_id']}){bcolors.ENDC}")
        # for member in self.voice_client.channel.members:
        #     if member.bot == False:
        #         self.loop.create_task(sendDM(member, "{} has connected ".format(user['name'])))

    def count_users(self):
        return self.mumble.users.count()

    def on_user_removed(self, user, session):
        self.voice_client = discord.utils.get(bot.voice_clients, channel=self.channel)
        print(f"{bcolors.FAIL}❌ User left Mumble: {user['name']} (ID: {user['user_id']}){bcolors.ENDC}")
        
        # Remove user from active speakers if they were speaking
        global active_speakers
        if user['user_id'] in active_speakers:
            del active_speakers[user['user_id']]
            update_speaker_display()
            
        # for member in self.voice_client.channel.members:
        #     if member.bot == False:
        #         self.loop.create_task(sendDM(member, "{} has disconnected".format(user['name'])))

    def get_parent_channels(self, channel_id):
        channel = self.mumble.channels[channel_id]
        parent_channel = channel['parent']
        parent_channel_name = self.mumble.channels[parent_channel]['name']
        # check if parent has a parent
        if parent_channel != 0:
            parent_channel_name = self.get_parent_channels(parent_channel) + "//" + parent_channel_name

        return parent_channel_name

    def get_all_channels(self):
        # get all channels and print them also get their names and ids
        channels = self.mumble.channels        
        channels = sorted(channels.items(), key=lambda x: x[1]['position'])
        
        top10 = []
        for channel_id, channel_data in channels:
            if channel_id == 0:
                continue
            channel_full_root = self.get_parent_channels(channel_id)
            top10.append([channel_full_root+"//"+channel_data['name'], channel_id, len(channel_data.get_users())])

        sortedArray = sorted(top10, key=lambda x: x[2], reverse=True)

        return sortedArray

    def join_channel(self, channel_id_passed):
        channel_id_passed = int(channel_id_passed)
        try:
            for channel_id, channel_data in self.mumble.channels.items():
                if channel_id == channel_id_passed:
                    channel = channel_id
                    break

            if channel is not None:
                self.mumble.channels[channel].move_in()
                return True
            else:
                return False
        except Exception:
            return False

    def disconnect (self):
        self.mumble.stop()
        self.mixing_stream.queue_stop()

    def run(self):
        self.mumble.callbacks.set_callback('sound_received', self.on_user_state_change)
        self.mumble.callbacks.set_callback('user_created', self.on_user_created)
        self.mumble.callbacks.set_callback('user_removed', self.on_user_removed)
        self.mumble.users.myself.mute()
        self.mumble.set_loop_rate(0.05)
        print(f"{bcolors.OKBLUE}🎧 Mumble relay started - listening for speakers...{bcolors.ENDC}")

@tasks.loop(seconds=60.0)
async def update_presence():
    if relayRunning:
        await bot.change_presence(status=discord.Status.dnd, activity=discord.Activity(type=discord.ActivityType.watching, name="Mumble"))
    else:
        await bot.change_presence(status=discord.Status.online, activity=discord.Activity(type=discord.ActivityType.listening, name="For Start"))

@bot.event
async def on_ready():
    print(bcolors.OKGREEN + f'We have logged in as {bot.user}' + bcolors.ENDC)
    synced = await bot.tree.sync()
    print(f"Synced {len(synced)} commands(s)")
    update_presence.start()


@bot.tree.command(name="add-user", description="Grant target user id comms access")
async def addUser(interaction: discord.Interaction, user_id: str):
    # Check if user_id is already in the filen
    with open("user_ids.json", "r") as f:
        user_ids = f.read().split("\n")
        if user_id in user_ids:
            await interaction.response.send_message("User ID already exists: " + user_id, ephemeral=True, delete_after=60)
            return
    await interaction.response.send_message("User ID has been added `" + user_id + "`", ephemeral=True, delete_after=60)
    try:
        with open("user_ids.json", "a") as f:
            f.write(f"{user_id}\n")
            print(f"{user_id} written to file")
    except Exception as e:
        print(f"Error writing message to file: {e}")

@bot.tree.command(name="add-mumble", description="Adds a mumble server to the list")
@commands.is_owner()
async def addMumble(interaction: discord.Interaction, short_name: str, url: str, port: int, username: str, password: str):
    # Check if user_id is already in the filen
    with open("mumble.json", "r") as f:
        mumble = f.read()
        mumble = json.loads(mumble)
        for server in mumble:
            if server == short_name:
                await interaction.response.send_message("Mumble server already exists: " + short_name, ephemeral=True, delete_after=60)
                return
        try:
            # push to json
            mumble[short_name] = {"url": url, "port": port, "username": username, "password": password}
            with open("mumble.json", "w") as f:
                f.write(json.dumps(mumble))
        except Exception as e:
            print(f"Error writing message to file: {e}")
    await interaction.response.send_message("Mumble server has been added `" + short_name + "`", ephemeral=True, delete_after=60)

@bot.tree.command(name="remove-mumble", description="Removes a mumble server from the list")
@commands.is_owner()
async def removeMumble(interaction: discord.Interaction, short_name: str):
    # Check if user_id is already in the filen
    with open("mumble.json", "r") as f:
        mumble = f.read()
        mumble = json.loads(mumble)
        for server in mumble:
            if server == short_name:
                del mumble[short_name]
                try:
                    with open("mumble.json", "w") as f:
                        f.write(json.dumps(mumble))
                    await interaction.response.send_message("Mumble server has been removed `" + short_name + "`", ephemeral=True, delete_after=60)
                    return
                except Exception as e:
                    print(f"Error writing message to file: {e}")

        await interaction.response.send_message("Mumble server does not exist: " + short_name, ephemeral=True, delete_after=60)

@bot.tree.command(name="mumble-list-channels", description="Lists channels of selected mumble server mumbe server")
async def getAllChannels(interaction: discord.Interaction):
    # if relay is already running, return
    if not relayRunning:
        await interaction.response.send_message("No relays are running", ephemeral=True, delete_after=60)
        return

    with open("user_ids.json", "r") as f:
       user_ids = f.read().split("\n")
       if str(interaction.user.id) not in user_ids:
           await interaction.response.send_message("You do not have permission to use this command", ephemeral=True, delete_after=60)
           return

    channels = mumble_instance.get_all_channels()
    embed = discord.Embed(title="Mumble Channels", description="10 Most Popular Mumble Channels", color=0x00ff00)
    for name, channel_id, users in channels:
        embed.add_field(name=name, value="ID `{}` | {} Users".format(channel_id, users), inline=False)
        if len(embed.fields) > 10:
            break
    await interaction.response.send_message(embed=embed, ephemeral=True, delete_after=60)

@bot.tree.command(name="start-relay", description="Connects client to selected mumbe server")
async def startRelay(interaction: discord.Interaction, short_name: str):
    # if relay is already running, return
    if relayRunning:
        await interaction.response.send_message("A Relay is already running, please kill it to start a new one", ephemeral=True, delete_after=60)
        return

    with open("user_ids.json", "r") as f:
       user_ids = f.read().split("\n")
       if str(interaction.user.id) not in user_ids:
           await interaction.response.send_message("You do not have permission to use this command", ephemeral=True, delete_after=60)
           return

    with open("mumble.json", "r") as f:
        mumbleRead = f.read()
        mumbleRead = json.loads(mumbleRead)
        for server in mumbleRead:
            if server == short_name:
				# join discord voice channel "comms relay"
                channel = bot.get_channel(voice_channel)
                await channel.connect()
                print("Connected to voice channel")
                global mumble_instance
                mumble_instance = Mumble(channel, mumbleRead[short_name]["url"], mumbleRead[short_name]["username"],port=mumbleRead[short_name]["port"], password=mumbleRead[short_name]["password"])
                mumbleReturn = mumble_instance.run()
                setRunning(True)
                setRelaying(short_name)
                # join discord voice channel "comms relay"
                await interaction.response.send_message("Relay started for "+short_name, ephemeral=True, delete_after=60)
                return
        await interaction.response.send_message("Mumble server does not exist: " + short_name, ephemeral=True, delete_after=60)

@bot.tree.command(name="stop-relay", description="Stops the relay")
async def stopRelay(interaction: discord.Interaction):
    # check if user is in user_ids.json
    with open("user_ids.json", "r") as f:
        user_ids = f.read().split("\n")
        if str(interaction.user.id) not in user_ids:
            await interaction.response.send_message("You do not have permission to use this command", ephemeral=True, delete_after=60)
            return
    # if relay is not running, return
    if not relayRunning:
        await interaction.response.send_message("No relays are running", ephemeral=True, delete_after=60)
        return

    with open("mumble.json", "r") as f:
        mumbleRead = f.read()
        mumbleRead = json.loads(mumbleRead)

        for server in mumbleRead:
            if server == Relaying:
                mumble_instance.disconnect()
                setRunning(False)
                setRelaying(None)

    for vc in bot.voice_clients:
        if vc.guild == interaction.guild:
            await vc.disconnect()
            print("Disconnected from voice channel")

            
    await interaction.response.send_message("Relay has been stopped", ephemeral=True, delete_after=60)

@bot.tree.command(name="mumble-all-users", description="Lists all mumble users")
async def getAllUsers(interaction: discord.Interaction):
    # check if user is in user_ids.json
    with open("user_ids.json", "r") as f:
        user_ids = f.read().split("\n")
        if str(interaction.user.id) not in user_ids:
            await interaction.response.send_message("You do not have permission to use this command", ephemeral=True, delete_after=60)
            return

    with open("user_ids.json", "r") as f:
        user_ids = f.read().split("\n")
        if str(interaction.user.id) not in user_ids:
            await interaction.response.send_message("You do not have permission to use this command", ephemeral=True, delete_after=60)
            return
    # if relay is not running, return
    if not relayRunning:
        await interaction.response.send_message("No relays are running", ephemeral=True, delete_after=60)
        return

    with open("mumble.json", "r") as f:
            mumbleRead = f.read()
            mumbleRead = json.loads(mumbleRead)

            for server in mumbleRead:
                if server == Relaying:
                    users = mumble_instance.count_users()

    await interaction.response.send_message("Connected Users: "+str(users), ephemeral=True, delete_after=60)

@bot.tree.command(name="mumble-current-channel", description="Gets the current channel the client is in")
async def getCurrentChannel(interaction: discord.Interaction):
    # check if user is in user_ids.json
    with open("user_ids.json", "r") as f:
        user_ids = f.read().split("\n")
        if str(interaction.user.id) not in user_ids:
            await interaction.response.send_message("You do not have permission to use this command", ephemeral=True, delete_after=60)
            return

    # if relay is not running, return
    if not relayRunning:
        await interaction.response.send_message("No relays are running", ephemeral=True, delete_after=60)
        return

    with open("mumble.json", "r") as f:
        mumbleRead = f.read()
        mumbleRead = json.loads(mumbleRead)

        for server in mumbleRead:
            if server == Relaying:
                channel = mumble_instance.get_current_channel()
                await interaction.response.send_message("Current Channel: "+channel['name'], ephemeral=True, delete_after=60)

@bot.tree.command(name="mumble-join-channel", description="Joins A Channel")
async def joinChannel(interaction: discord.Interaction, channel_id: str):
    # if relay is not running, return
    if not relayRunning:
        await interaction.response.send_message("No relays are running", ephemeral=True, delete_after=60)
        return

    with open("mumble.json", "r") as f:
        mumbleRead = f.read()
        mumbleRead = json.loads(mumbleRead)
        
        for server in mumbleRead:
            if server == Relaying:   
                joinChannel = mumble_instance.join_channel(channel_id)
                if joinChannel:
                    await interaction.response.send_message("Joined channel: "+channel_id, ephemeral=True, delete_after=60)
                else:
                    await interaction.response.send_message("Channel does not exist: "+channel_id, ephemeral=True, delete_after=60)

bot.run(bot_token)