import asyncio
import atexit
import errno
import os
import re
import secrets
import signal
import socket
import subprocess
import time
from collections import deque
from contextlib import contextmanager, suppress

import dbus
from bleak import BleakClient, BleakError, BleakScanner
from blessed import Terminal
from nuxbt import Nuxbt, PRO_CONTROLLER
from nuxbt.bluez import is_nuxbt_plugin_enabled
from nuxbt.tui import InputTUI

MIDI_SERVICE = "03b80e5a-ede8-4b33-a751-6ce34ec4c700"
MIDI_CHARACTERISTIC = "7772e5db-3868-4112-a1a9-f2669d106bf3"
BLUETOOTH_ADAPTER = "hci0"
ADAPTER_PATH = f"/org/bluez/{BLUETOOTH_ADAPTER}"
BLUETOOTH_SERVICE = "org.bluez"
ADAPTER_INTERFACE = "org.bluez.Adapter1"
DEVICE_INTERFACE = "org.bluez.Device1"
DBUS_PROPS_INTERFACE = "org.freedesktop.DBus.Properties"
GAMEPAD_CLASS = 0x002508
# Leave time for the game to sample modifiers or a released note button.
INPUT_SETTLE_SECONDS = 0.035
TERMINAL_PULSE_SECONDS = 0.12
SYSEX_COMMON_LENGTHS = {0xF1: 1, 0xF2: 2, 0xF3: 1, 0xF6: 0, 0xF7: 0}
CONTROL_GROUPS = {"DPAD": "D-Pad", "LS": "Left Stick", "RS": "Right Stick"}
ARROW_KEYS = {"KEY_UP", "KEY_DOWN", "KEY_LEFT", "KEY_RIGHT"}

# from jiaqhuan's CC BY 4.0 fingering chart into MIDI and NUXBT values.
# https://github.com/jiaqhuan/zelda-ocarina-switch2/blob/main/docs/technical-analysis.md
FINGERINGS = {
    59: ("L", "DPAD_DOWN", -100),  # B3
    60: ("L", None, -100),
    61: ("L", "DPAD_DOWN", 0),
    62: ("L", None, 0),
    63: ("L", "DPAD_UP", 0),
    64: ("R", "DPAD_DOWN", 0),
    65: ("R", None, 0),
    66: ("R", "DPAD_UP", 0),
    67: ("R", None, 100),
    68: ("A", "DPAD_DOWN", 0),
    69: ("A", None, 0),
    70: ("A", "DPAD_UP", 0),
    71: ("Y", None, 0),
    72: ("Y", "DPAD_UP", 0),
    73: ("X", "DPAD_DOWN", 0),
    74: ("X", None, 0),
    75: ("X", "DPAD_UP", 0),
    76: ("X", None, 100),
    77: ("X", "DPAD_UP", 100),  # F5
}


def note_events(packet):
    """Yield (channel, key, pressed) from a BLE MIDI notification."""
    if len(packet) < 2 or packet[0] & 0xC0 != 0x80 or packet[1] < 0x80:
        return

    offset = 1
    running_status = None
    while offset < len(packet):
        # Timestamp low precedes an explicit status and can also precede
        # a running-status message. Bare data uses the previous timestamp.
        if packet[offset] >= 0x80:
            offset += 1
            if offset == len(packet):
                return

        status = packet[offset]
        if status >= 0x80:
            offset += 1
            if status >= 0xF8:
                continue
            running_status = status if status < 0xF0 else None
            if status == 0xF0:
                while offset < len(packet) and packet[offset] < 0x80:
                    offset += 1
                continue
        elif running_status is not None:
            status = running_status
        else:
            return

        kind = status & 0xF0
        if kind == 0xF0:
            length = SYSEX_COMMON_LENGTHS.get(status)
            if length is None:
                return
        else:
            length = 1 if kind in (0xC0, 0xD0) else 2

        data = packet[offset : offset + length]
        if len(data) != length or any(byte >= 0x80 for byte in data):
            return
        offset += length
        if kind in (0x80, 0x90):
            yield status & 0x0F, data[0], kind == 0x90 and data[1] != 0


async def play(nuxbt, send_midi, device, screen):
    held = {}
    changed = asyncio.Event()
    disconnected = False
    sounding = None
    last_button = None
    released_at = None

    def on_notification(_characteristic, packet):
        if disconnected:
            return
        for channel, note, pressed in note_events(packet):
            if note not in FINGERINGS:
                if pressed:
                    screen.log(f"{note} Note On -> Ignored (outside ocarina range)")
                continue
            key = (channel, note)
            held.pop(key, None)
            if pressed:
                held[key] = object()
        changed.set()

    def on_disconnect(_client):
        nonlocal disconnected
        disconnected = True
        send_midi(None)
        screen.midi = f"Disconnected - {device.address}"
        screen.log(f"MIDI disconnected: {device.address}")
        changed.set()

    def latest_note():
        key = next(reversed(held), None)
        return (key[1], held[key]) if key is not None else None

    def log_note_off():
        nonlocal sounding
        if sounding is not None:
            screen.log(
                f"{sounding[0]} Note Off -> {fingering_label(sounding[0])} (Note Off)"
            )
            sounding = None

    async with BleakClient(
        device,
        disconnected_callback=on_disconnect,
        bluez={"adapter": BLUETOOTH_ADAPTER},
    ) as keyboard:
        await keyboard.start_notify(MIDI_CHARACTERISTIC, on_notification)
        screen.midi = device_label(device)
        screen.log("MIDI connected. Ready to play.")

        while not disconnected:
            await changed.wait()
            changed.clear()
            if disconnected:
                break

            note = latest_note()
            if note == sounding:
                continue

            if note is None:
                send_midi(None)
                log_note_off()
                if last_button is not None and released_at is None:
                    released_at = time.monotonic()
                continue

            button, dpad, stick_y = FINGERINGS[note[0]]
            settle = INPUT_SETTLE_SECONDS if (dpad or stick_y) else 0.0
            if button == last_button:
                button_settle = (
                    INPUT_SETTLE_SECONDS
                    if released_at is None
                    else INPUT_SETTLE_SECONDS - (time.monotonic() - released_at)
                )
                settle = max(settle, button_settle)

            packet = nuxbt.create_input_packet()
            if dpad:
                packet[dpad] = True
            packet["L_STICK"]["Y_VALUE"] = stick_y

            if settle > 0:
                if sounding is not None or dpad or stick_y:
                    send_midi(packet)
                if last_button is not None and released_at is None:
                    released_at = time.monotonic()
                log_note_off()
                await asyncio.sleep(settle)
                if disconnected or note != latest_note():
                    send_midi(None)
                    continue

            packet[button] = True
            send_midi(packet)
            log_note_off()
            screen.log(f"{note[0]} Note On -> {fingering_label(note[0])} (Note On)")
            sounding = note
            last_button = button
            released_at = None


def control_label(control):
    group, _, direction = control.partition("_")
    return (
        f"{CONTROL_GROUPS[group]} {direction.title()}"
        if group in CONTROL_GROUPS
        else control
    )


def fingering_label(note):
    button, dpad, stick_y = FINGERINGS[note]
    labels = [button]
    if dpad:
        labels.append(control_label(dpad))
    if stick_y:
        labels.append("Left Stick Up" if stick_y > 0 else "Left Stick Down")
    return " + ".join(labels)


def device_label(device):
    name = "".join(
        character for character in (device.name or "") if character.isprintable()
    )
    name = " ".join(name.split()) or "Unnamed MIDI device"
    return f"{name} - {device.address}"


def read_key(term, timeout=0):
    key = term.inkey(timeout=timeout, esc_delay=0)
    if not key:
        return ""
    if key.is_sequence:
        return "KEY_ENTER" if key.name == "KEY_RETURN" else key.name
    text = str(key)
    if text == "\x1b":
        return "KEY_ESCAPE"
    if text in ("\n", "\r"):
        return "KEY_ENTER"
    return text.lower()


class SessionScreen:
    def __init__(self, term):
        self.term = term
        self.address = "Preparing..."
        self.switch = "Pairing..."
        self.midi = "Not connected"
        self.prompt = ""
        self.logs = deque(maxlen=200)
        self._log_seq = 0
        self._last_state = None
        self.previous_frame = None

    def log(self, message):
        self.logs.append(f"{time.strftime('%H:%M:%S')}  {' '.join(message.split())}")
        self._log_seq += 1

    def render(self):
        term = self.term
        width, height = max(1, term.width - 1), max(1, term.height)
        state = (
            width,
            height,
            self.address,
            self.switch,
            self.midi,
            self.prompt,
            self._log_seq,
        )
        if state == self._last_state:
            return
        self._last_state = state

        footer = [
            f"Pro Controller: {self.address}   Switch 2: {self.switch}",
            f"MIDI: {self.midi}",
            "WASD: Left Stick | Arrow keys: Right Stick | G/V/N/B: D-Pad Up/Left/Right/Down",
            "I/J/K/L: X/Y/B/A | 1/2/8/9: L/ZL/R/ZR | E: L+R",
            "6/7: Minus/Plus | [ / ]: Capture/Home | P: Pair MIDI | Q: Quit",
        ]
        if self.prompt:
            footer.append(self.prompt)
        footer = [line for item in footer for line in term.wrap(item, width=width)]
        if height == 1:
            rows = footer[-1:]
        else:
            footer = footer[-max(1, height - 2) :]
            visible = max(0, height - len(footer) - 1)
            logs = list(self.logs)[-visible:] if visible else []
            rows = logs + [""] * (visible - len(logs)) + ["─" * width] + footer
        frame = tuple(term.truncate(row, width) for row in rows)
        if frame != self.previous_frame:
            print(
                "".join(
                    term.move_yx(index, 0) + line + term.clear_eol
                    for index, line in enumerate(frame)
                ),
                end="",
                flush=True,
            )
            self.previous_frame = frame


async def choose_midi(screen):
    while True:
        screen.prompt = "Scanning for BLE MIDI devices... | Esc: Back | Q: Quit"
        screen.log("Scanning for BLE MIDI devices")
        scan = asyncio.create_task(
            BleakScanner.discover(
                timeout=5,
                service_uuids=[MIDI_SERVICE],
                return_adv=True,
                bluez={"adapter": BLUETOOTH_ADAPTER},
            )
        )
        try:
            while not scan.done():
                screen.render()
                key = read_key(screen.term)
                if key == "q":
                    raise KeyboardInterrupt
                if key == "KEY_ESCAPE":
                    screen.log("MIDI scan canceled")
                    return None
                await asyncio.sleep(0.03)
            advertisements = scan.result()
            devices = sorted(
                (
                    device
                    for device, data in advertisements.values()
                    if MIDI_SERVICE in (uuid.lower() for uuid in data.service_uuids)
                ),
                key=lambda device: ((device.name or "").casefold(), device.address),
            )
        except (BleakError, OSError, TimeoutError) as error:
            screen.log(f"MIDI scan failed: {error}")
            devices = []
        finally:
            if not scan.done():
                scan.cancel()
                with suppress(asyncio.CancelledError, BleakError, OSError):
                    await scan

        screen.log(f"BLE MIDI devices found: {len(devices)}")
        for number, device in enumerate(devices, 1):
            screen.log(f"{number}. {device_label(device)}")
        selected = 0
        while True:
            hint = "S: Rescan | Esc: Back | Q: Quit"
            if devices:
                hint = f"Up/Down: Select | Enter: Connect | {hint} | {selected + 1}/{len(devices)} {device_label(devices[selected])}"
            screen.prompt = hint
            screen.render()
            key = read_key(screen.term)
            if key == "q":
                raise KeyboardInterrupt
            if key == "KEY_ESCAPE":
                return None
            if key == "s":
                break
            if devices:
                if key == "KEY_ENTER":
                    return devices[selected]
                if key == "KEY_UP":
                    selected = (selected - 1) % len(devices)
                elif key == "KEY_DOWN":
                    selected = (selected + 1) % len(devices)
            await asyncio.sleep(0.03)


async def run_controls(nuxbt, controller, screen):
    neutral = nuxbt.create_input_packet()
    midi_active = False
    manual_packet = neutral
    manual_until = 0.0
    term = screen.term

    def send_midi(packet):
        nonlocal midi_active, manual_packet
        if packet is not None or midi_active:
            manual_packet = neutral
            nuxbt.set_controller_input(
                controller, neutral if packet is None else packet
            )
        midi_active = packet is not None

    async def read_midi(device):
        screen.midi = f"Connecting - {device_label(device)}"
        screen.log(f"Connecting to MIDI device: {device_label(device)}")
        try:
            await play(nuxbt, send_midi, device, screen)
        except (BleakError, TimeoutError, OSError, EOFError) as error:
            screen.midi = f"Connection failed - {device.address}"
            screen.log(f"MIDI connection failed: {error}")
        finally:
            send_midi(None)

    async def stop_midi(task):
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    midi_task = None
    try:
        while True:
            screen.render()
            if midi_task is not None and midi_task.done():
                midi_task.result()
                midi_task = None
            name = read_key(term)
            if name == "q":
                return
            if name == "p":
                if manual_packet is not neutral:
                    manual_packet = neutral
                    nuxbt.set_controller_input(controller, neutral)
                try:
                    device = await choose_midi(screen)
                finally:
                    screen.prompt = ""
                if device is not None:
                    await stop_midi(midi_task)
                    send_midi(None)
                    midi_task = asyncio.create_task(read_midi(device))
                continue

            now = time.monotonic()
            control = InputTUI.KEYMAP.get(name)
            if not midi_active and (control is not None or name == "e"):
                manual_packet = nuxbt.create_input_packet()
                if name == "e":
                    manual_packet["L"] = manual_packet["R"] = True
                    target = "L + R"
                elif isinstance(control, dict):
                    stick = control["stick_data"]
                    manual_packet[stick["stick_name"]]["X_VALUE"] = int(stick["x"])
                    manual_packet[stick["stick_name"]]["Y_VALUE"] = int(stick["y"])
                    target = control_label(control["control"])
                else:
                    manual_packet[control] = True
                    target = control_label(control)
                nuxbt.set_controller_input(controller, manual_packet)
                if name in ARROW_KEYS:
                    key_label = f"{name.removeprefix('KEY_').title()} Arrow"
                else:
                    key_label = (
                        name.removeprefix("KEY_").title()
                        if name.startswith("KEY_")
                        else name.upper()
                    )
                screen.log(f"{key_label} -> {target}")
                manual_until = now + TERMINAL_PULSE_SECONDS
            elif manual_packet is not neutral and now >= manual_until:
                manual_packet = neutral
                nuxbt.set_controller_input(controller, neutral)
            await asyncio.sleep(0.01)
    finally:
        try:
            nuxbt.set_controller_input(controller, neutral)
        finally:
            await stop_midi(midi_task)


def wait_for_switch(nuxbt, controller, screen):
    screen.log("Open Controllers > Change Grip/Order on the Switch 2.")
    screen.render()
    reminder_at = time.monotonic() + 10
    radio_checked = False
    while True:
        status = nuxbt.state[controller]
        if status["state"] == "connected":
            screen.switch = str(status["last_connection"])
            screen.log(f"Switch 2 connected: {screen.switch}")
            return
        if status["state"] == "crashed":
            raise OSError(f"NUXBT controller stopped\n{status['errors']}")
        if status["state"] == "connecting" and not radio_checked:
            warning = ensure_pairing_radio()
            if warning:
                screen.log(warning)
            radio_checked = True
        if reminder_at is not None and time.monotonic() >= reminder_at:
            screen.log(
                "Still waiting for Switch 2. Reopen Change Grip/Order if needed."
            )
            reminder_at = None
        screen.render()
        if read_key(screen.term, timeout=0.1) == "q":
            raise KeyboardInterrupt


def read_scan_enable():
    # Read the chip directly. BlueZ and hciconfig can show cached scan flags.
    result = subprocess.run(
        ["hcitool", "-i", BLUETOOTH_ADAPTER, "cmd", "0x03", "0x0019"],
        capture_output=True,
        text=True,
        check=True,
        timeout=2,
    )
    for line in result.stdout.upper().splitlines():
        fields = line.split()
        if len(fields) == 5 and fields[1:4] == ["19", "0C", "00"]:
            return int(fields[4], 16)
    return None


def ensure_pairing_radio():
    command = ["hciconfig", BLUETOOTH_ADAPTER, "class"]

    def class_value():
        result = subprocess.run(
            command, capture_output=True, text=True, check=True, timeout=2
        )
        match = re.search(r"\bClass:\s*(0x[0-9a-fA-F]+)", result.stdout)
        return int(match[1], 16) if match else None

    try:
        # NUXBT marks the controller connecting before setting discoverability
        # and writing its class. Allow that initial setup to finish first.
        time.sleep(0.3)
        current = class_value()
        if current is None:
            return "Could not read the Bluetooth device class."
        if current != GAMEPAD_CLASS:
            subprocess.run(
                [*command, f"0x{GAMEPAD_CLASS:06x}"],
                capture_output=True,
                check=True,
                timeout=2,
            )
            if class_value() != GAMEPAD_CLASS:
                return "The Bluetooth adapter did not accept the Pro Controller device class."
    except (OSError, subprocess.SubprocessError) as error:
        return f"Could not set the Pro Controller device class: {error}"

    try:
        scan = read_scan_enable()
        if scan is None:
            return "Could not read the adapter's Classic Bluetooth scan state."
        if scan != 0x03:
            # NUXBT's raw HCI Reset on exit can reset the chip's scan bits
            # while the kernel still considers the adapter discoverable.
            subprocess.run(
                ["hcitool", "-i", BLUETOOTH_ADAPTER, "cmd", "0x03", "0x001A", "0x03"],
                capture_output=True,
                check=True,
                timeout=2,
            )
            if read_scan_enable() != 0x03:
                return "The adapter did not enable Inquiry Scan and Page Scan."
    except (OSError, subprocess.SubprocessError) as error:
        return f"Could not restore Classic Bluetooth scanning: {error}"
    return None


def release_controller(nuxbt, controller):
    status = nuxbt.state.get(controller)
    if status is None:
        return
    address = status["last_connection"]
    adapter = status["adapter_path"]
    try:
        if status["state"] == "connected":
            nuxbt.set_controller_input(controller, nuxbt.create_input_packet())
            time.sleep(INPUT_SETTLE_SECONDS)
    finally:
        nuxbt.remove_controller(controller)
        if address:
            # Removal is queued. Let NUXBT stop its worker before disconnecting
            # the link, otherwise the worker can try to reconnect to the Switch.
            deadline = time.monotonic() + 1
            while controller in nuxbt.state and time.monotonic() < deadline:
                time.sleep(0.02)
            disconnect_switch(adapter, address)


@contextmanager
def system_bus():
    bus = dbus.SystemBus(private=True)
    try:
        yield bus
    finally:
        bus.close()


def disconnect_switch(adapter, address):
    path = f"{adapter}/dev_{address.upper().replace(':', '_')}"
    try:
        with system_bus() as bus:
            device = bus.get_object(BLUETOOTH_SERVICE, path, introspect=False)
            props = dbus.Interface(device, DBUS_PROPS_INTERFACE)
            if not props.Get(DEVICE_INTERFACE, "Connected", timeout=2):
                return
            dbus.Interface(device, DEVICE_INTERFACE).Disconnect(timeout=3)
            deadline = time.monotonic() + 2
            while props.Get(DEVICE_INTERFACE, "Connected", timeout=1):
                if time.monotonic() >= deadline:
                    print(f"Switch 2 is still connected ({address}).", flush=True)
                    return
                time.sleep(0.1)
    except dbus.DBusException as error:
        if error.get_dbus_name() not in {
            "org.bluez.Error.NotConnected",
            "org.freedesktop.DBus.Error.UnknownObject",
        }:
            print(
                f"Could not confirm Switch 2 disconnected ({address}): {error}",
                flush=True,
            )


def adapter_properties():
    with system_bus() as bus:
        device = bus.get_object(BLUETOOTH_SERVICE, ADAPTER_PATH, introspect=False)
        return dbus.Interface(device, DBUS_PROPS_INTERFACE).GetAll(
            ADAPTER_INTERFACE, timeout=2
        )


def set_adapter_power(powered):
    with system_bus() as bus:
        device = bus.get_object(BLUETOOTH_SERVICE, ADAPTER_PATH, introspect=False)
        dbus.Interface(device, DBUS_PROPS_INTERFACE).Set(
            ADAPTER_INTERFACE,
            "Powered",
            dbus.Boolean(powered, variant_level=1),
            timeout=6,
        )


def new_controller_address(original):
    while True:
        suffix = ":".join(f"{byte:02X}" for byte in secrets.token_bytes(3))
        address = f"7C:BB:8A:{suffix}"
        if address != original:
            return address


def set_controller_address(address):
    # Broadcom Write BD_ADDR uses least-significant byte first. A successful
    # hcitool process alone does not indicate a successful controller command.
    subprocess.run(["hciconfig", BLUETOOTH_ADAPTER, "up"], check=True, timeout=8)
    octets = [f"0x{byte}" for byte in reversed(address.split(":"))]
    command = ["hcitool", "-i", BLUETOOTH_ADAPTER, "cmd", "0x3F", "0x0001", *octets]
    for attempt in range(3):
        result = subprocess.run(
            command, capture_output=True, text=True, check=True, timeout=5
        )
        status = next(
            (
                fields[3]
                for line in result.stdout.upper().splitlines()
                if len(fields := line.split()) == 4 and fields[1:3] == ["01", "FC"]
            ),
            None,
        )
        if status is not None:
            if status != "00":
                raise OSError(
                    f"The adapter rejected the Broadcom address command (0x{status.lower()})."
                )
            break
        # A preceding NUXBT reset can complete just as hcitool is listening.
        if attempt < 2:
            time.sleep(0.15)
    else:
        raise OSError("The adapter did not acknowledge the Broadcom address command.")
    subprocess.run(["hciconfig", BLUETOOTH_ADAPTER, "down"], check=True, timeout=8)
    subprocess.run(["hciconfig", BLUETOOTH_ADAPTER, "up"], check=True, timeout=8)
    subprocess.run(["systemctl", "restart", "bluetooth"], check=True, timeout=15)

    deadline = time.monotonic() + 4
    while True:
        with suppress(dbus.DBusException):
            if str(adapter_properties()["Address"]).upper() == address:
                return
        if time.monotonic() >= deadline:
            raise OSError(
                f"BlueZ did not report the expected Bluetooth address {address}."
            )
        time.sleep(0.1)


def stop_nuxbt(nuxbt):
    # Finish NUXBT's cleanup before changing the adapter back. Its worker
    # sends an HCI Reset on exit, which must not race the restore.
    atexit.unregister(nuxbt._on_exit)
    try:
        for process in (nuxbt.controllers, nuxbt.agent_process):
            if process.is_alive():
                process.terminate()
            process.join(timeout=2)
            if process.is_alive():
                process.kill()
                process.join(timeout=1)
    finally:
        nuxbt._on_exit()


def run_session(screen, address):
    screen.address = address
    screen.log(f"Pro Controller address: {address}")
    screen.render()

    # Ctrl+C belongs to the foreground app. Its explicit cleanup
    # stops the NUXBT workers after releasing the virtual controller.
    previous_sigint = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        nuxbt = Nuxbt()
    finally:
        signal.signal(signal.SIGINT, previous_sigint)
    try:
        controller = nuxbt.create_controller(PRO_CONTROLLER, adapter_path=ADAPTER_PATH)
        try:
            wait_for_switch(nuxbt, controller, screen)
            asyncio.run(run_controls(nuxbt, controller, screen))
        finally:
            with suppress(BrokenPipeError, ConnectionResetError, EOFError):
                release_controller(nuxbt, controller)
    finally:
        stop_nuxbt(nuxbt)


def restore_adapter(address, powered):
    restored = True
    try:
        set_controller_address(address)
        print(f"Restored Bluetooth adapter address: {address}", flush=True)
    except (OSError, dbus.DBusException, subprocess.SubprocessError) as error:
        print(
            f"Could not restore Bluetooth adapter address {address}: {error}",
            flush=True,
        )
        restored = False

    try:
        if bool(adapter_properties()["Powered"]) != powered:
            set_adapter_power(powered)
    except dbus.DBusException as error:
        print(f"Could not restore Bluetooth adapter power state: {error}", flush=True)
        restored = False
    return restored


def run_app():
    if os.geteuid() != 0:
        print(
            "Run sudo .venv/bin/python main.py to manage the Bluetooth adapter.",
            flush=True,
        )
        return 1
    if not is_nuxbt_plugin_enabled():
        print("The NUXBT BlueZ override is not enabled.", flush=True)
        return 1
    term = Terminal()
    if not term.is_a_tty:
        print("Start midi2ocarina in an interactive terminal.", flush=True)
        return 1

    app_pid = os.getpid()
    restoring = False

    def stop_on_term(*_):
        if os.getpid() != app_pid:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            signal.raise_signal(signal.SIGTERM)
            return
        if not restoring:
            raise KeyboardInterrupt

    previous_sigterm = signal.signal(signal.SIGTERM, stop_on_term)
    restore_failed = False
    result = 0
    try:
        adapter = adapter_properties()
        original = str(adapter["Address"]).upper()
        powered = bool(adapter["Powered"])
        address = new_controller_address(original)
        restore_needed = False
        try:
            with term.fullscreen(), term.hidden_cursor(), term.cbreak(), term.keypad():
                screen = SessionScreen(term)
                screen.log(f"Changing Bluetooth address: {original} -> {address}")
                screen.render()
                # A failed or interrupted write may already have changed the chip.
                restore_needed = True
                set_controller_address(address)
                run_session(screen, address)
        finally:
            if restore_needed:
                restoring = True
                previous_sigint = signal.signal(signal.SIGINT, signal.SIG_IGN)
                try:
                    restore_failed = not restore_adapter(original, powered)
                finally:
                    signal.signal(signal.SIGINT, previous_sigint)
    except KeyboardInterrupt:
        pass
    except (OSError, dbus.DBusException, subprocess.SubprocessError) as error:
        print(f"Controller session failed: {error}", flush=True)
        result = 1
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
    return 1 if restore_failed else result


def main():
    # An abstract Unix socket reserves the app name without leaving a lockfile.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as instance:
        try:
            instance.bind("\0midi2ocarina")
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
            print("midi2ocarina is already running in another terminal.", flush=True)
            return 1

        # NUXBT forks workers. Only the foreground app should hold this socket.
        os.register_at_fork(after_in_child=instance.close)
        return run_app()


if __name__ == "__main__":
    raise SystemExit(main())
