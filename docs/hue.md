# Hue music sync

“Spiel meine Party-Playlist und lass das Licht im Takt pulsieren.” Cara starts playback with the Spotify or Sonos skill, then asks [hue-beatsync](https://github.com/mathisarends/hue-beatsync) to drive a Hue Entertainment area. If music is already playing, say “Lass eine Welle durch die Lampen laufen, maximal 30 Prozent hell.” Say “Nur die Lichtshow aus” to leave the music playing.

1. Create a Hue Entertainment area in the Hue app. Set `HUE_BRIDGE_IP`, `HUE_APP_KEY` and `HUE_CLIENT_KEY` in the BeatSync checkout's `.env`. Use the same bridge as Cara's voice lights.
2. In that checkout, set `area` to the exact area name and `audio.device` to an input that hears the music in `beatsync.yml`. For Sonos, use a microphone near the speaker. Playback on a separate speaker does not reach the computer's audio output. Keep `audio.exclusive` off when sharing a microphone with Cara.
3. From Cara's repository with the two checkouts side by side, run the server in a separate terminal. On Windows, run it natively so it can access the audio inputs.

   ```powershell
   uv run --directory ../hue-beatsync --extra sounddevice python -m hue_beatsync.server
   ```

   Check [areas](http://127.0.0.1:8765/areas), [audio inputs](http://127.0.0.1:8765/devices) and [status](http://127.0.0.1:8765/status) locally. Keep this unauthenticated server on loopback.

4. Add the following to `~/.cara/cara.yml` and restart Cara. Text chat uses its own settings file. The tools use HTTP and work without the Cara `hue` extra. That extra enables voice feedback and direct light commands.

   ```yaml
   hue_beatsync:
     url: http://127.0.0.1:8765
   ```

   The shorthand `hue_beatsync: {}` uses the same URL. For room routing, add `hue_area: Sofa` to the relevant room in [cara.yml](../examples/cara.yml). This is an Entertainment area name, separate from `hue_room`. Without a requested area, BeatSync uses its default. Selecting an area does not change the audio input.

Cara starts sync on request or according to a preference you give her. Choose `pulse` for bass, `sweep` for traveling waves or `spectrum` for an equalizer. Brightness limits the output and intensity sets how strongly it reacts. Both range from 0 to 100. Changes apply to one stream and leave the server defaults intact.

The server runs one stream at a time. It continues across conversations and even if Cara exits. Changing the effect requires stopping and starting the stream.

With both `music_output` and `hue_area` set in a room, the direct Sonos shortcut “Musik aus” also stops a sync Cara started there. Cara checks the active area before stopping. The server identifies a stream only by area, so it cannot distinguish a replacement started in the same area between checks. Pausing, skipping a track or reaching the end of a playlist leaves sync running. Say “Lichtshow aus” to end it separately.
