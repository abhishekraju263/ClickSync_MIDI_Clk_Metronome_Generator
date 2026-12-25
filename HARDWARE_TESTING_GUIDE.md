# Click Sync — Hardware MIDI & Audio Testing Guide

A step-by-step guide for verifying **Click Sync** with a physical USB MIDI keyboard (Yamaha, Roland, Korg, Nord, Akai, etc.) or a virtual MIDI loopback DAW.

---

## Step 1: Connect Hardware & Enable MIDI Clock Output

1. **Plug in wired headphones** to your laptop's 3.5 mm headphone jack.  
   *(Avoid Bluetooth headphones during live timing tests, as Bluetooth codecs add significant output delay.)*
2. **Connect your keyboard to the laptop** using a USB-B to USB-A/C cable (or a USB-MIDI interface for 5-pin DIN MIDI keyboards).
3. **Enable MIDI Clock Output on the keyboard** (many keyboards disable clock transmission by default):
   - **Yamaha PSR-SX700:** `Menu` → `MIDI` → `System` → set **Clock Out = On** (and ensure the active MIDI template transmits Clock, Start, and Stop).
   - **Roland / Korg / Nord / other keyboards:** Open `Global` / `System` / `MIDI` settings and enable **MIDI Clock = Internal / Transmit**, **Sync Out = On**, or **Send Clock + Transport**.

---

## Step 2: Launch Click Sync & Configure Audio + MIDI

1. Launch the application from PowerShell:
   ```powershell
   cd D:\BandClick
   .\.venv\Scripts\python.exe run_click_sync.py
   ```
2. On the **CONSOLE** tab under **MIDI & WASAPI AUDIO I/O**:
   - **Audio Out:** Select your wired headphone output (e.g., `Speaker/HP (Realtek(R) Audio)` on Windows WASAPI).
   - Keep **Prefer WASAPI Exclusive (Shared fallback)** checked.
   - Start with a buffer size of `256` or `512 samples` and click **Apply Audio**.
   - Confirm `Mode:` displays `WASAPI Exclusive` (or `WASAPI Shared (Fallback)` if another application is holding the audio device).
   - **MIDI In:** Click **Scan**, select your keyboard's MIDI port, and click **Connect**.
   - Confirm the top-right **MIDI SYNC** indicator changes from `DISCONNECTED` to `MIDI`.

---

## Step 3: Physical Hardware Verification Checklist

Switch to the **DIAGNOSTICS** tab to observe real-time telemetry while operating your keyboard:

1. **MIDI Clock Detection (`0xF8`):**
   - Check `Clock pulses / Hz` and `Estimated BPM`.
   - Some keyboards transmit clock continuously when idle; others transmit clock only during playback.
   - At `120 BPM`, `Hz` should settle around **`48.00`** (`BPM × 24 / 60`).
2. **Start (`0xFA`) and Stop (`0xFC`):**
   - Press **Start** on the keyboard's style, rhythm, or sequencer.
   - Confirm the transport switches to `PLAYING • MIDI`, beat-group pads illuminate from Beat 1, and clicks play cleanly in headphones.
   - Press **Stop** and verify playback halts cleanly without audio pops.
3. **Tempo Changes During Playback:**
   - Adjust the keyboard's tempo dial up and down while playing (for example, `100` → `140` → `90` BPM).
   - Confirm `Estimated BPM` tracks the change smoothly, `PLL phase error` returns near `0.000 pulses`, and no beats are skipped or double-triggered.
4. **Continue (`0xFB`) & Song Position Pointer (`0xF2`):**
   - If your keyboard or sequencer supports Pause/Continue or bar cueing, pause or move the song position and press Continue.
   - Confirm the `Start / Cont / Stop / SPP` row increments `Cont` / `SPP` and playback resumes on the cued bar/beat.
5. **Buffer Size & Underrun Check:**
   - Monitor `Underruns / Overruns` and `Callback last / max`.
   - If `Underruns` stays at `0`, you can test smaller buffers (`512` → `256` → `128 samples`) on the **CONSOLE** tab and click **Apply Audio**. If any underruns occur, step the buffer size back up.
6. **Disconnect & Reconnect Recovery:**
   - Unplug the USB MIDI cable while connected: within ~0.5 seconds the click keeps playing FREE-RUN at the current tempo and beat position (**MIDI SYNC** shows `FREE RUN`). It does not stop for the drummer.
   - Plug the cable back in: Click Sync automatically re-opens the port by name and re-syncs on the next Clock/Continue without restarting the click. If the original device is gone but another MIDI device is connected, it switches to that device and syncs to it.
   - To halt the click intentionally, press Stop (`0xFC`) on the device or the app's Stop button.

---

## Step 4: Measuring Real-World Audio Alignment (Optional)

To measure actual hardware synchronization offset in milliseconds:

1. Record your keyboard's audio output (e.g., an internal rimshot/metronome beat) onto one channel and Click Sync's laptop headphone output onto a second channel (using an audio interface or recorder).
2. Inspect both waveforms side by side in an audio editor (such as Audacity) and measure the time offset in milliseconds between transients.
3. Ensure `WASAPI Exclusive` is active and test `128` vs. `256` sample buffers to choose the best latency/stability trade-off for your laptop.

---

## Alternative: Testing Live Driver Behavior with a Virtual MIDI Loopback (loopMIDI + DAW)

If you want to test the real `RtMidiSource` driver (`0xF8`, `0xFA`, `0xFB`, `0xFC`, `0xF2`) without physical hardware:

1. Create a virtual MIDI port using **loopMIDI** (for example, `Click Sync`).
2. In any DAW (Ableton Live, Reaper, FL Studio, etc.), enable **Sync / MIDI Clock Output** for `Click Sync`.
3. In Click Sync, click **Scan**, select `Click Sync`, and click **Connect**.
4. Test Play, Pause/Continue, bar scrubbing (SPP), and tempo automation from the DAW while monitoring the **DIAGNOSTICS** tab.
