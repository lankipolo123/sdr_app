import configparser
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QEventLoop, QTimer

FAILURES = []
UNCAUGHT = []


def check(label: str, condition: bool):
    print(f"[{'PASS' if condition else 'FAIL'}] {label}")
    if not condition:
        FAILURES.append(label)


def pump(ms: int):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def main():
    def excepthook(exc_type, exc_value, exc_tb):
        import traceback
        UNCAUGHT.append("".join(traceback.format_exception(exc_type, exc_value, exc_tb)))
    sys.excepthook = excepthook

    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    from styles.theme_colors import app_palette, build_global_qss
    app.setPalette(app_palette())
    app.setStyleSheet(build_global_qss())

    from tests.fake_hardware import FakeSDR, install_fake_dll

    from utils.config_service import ConfigService
    from utils.logging_service import setup_logger
    from hooks.use_channels import MAX_CHANNELS, QUERY_TIMEOUT_MS, QUERY_MAX_ATTEMPTS
    from hooks.use_channel import RESPONSE_TIMEOUT_MS, RETRY_MAX_ATTEMPTS
    from hooks.use_app import AppController
    from pages.main_page import MainWindow
    from components.confirm_dialog import ConfirmDialog
    from components.channel_card import SLIDER_SEND_DEBOUNCE_MS
    from services.protocol import commands, constants as c
    from services.protocol.packet_parser import ParsedFrame
    from state.level_map import LEVEL_LABELS, LEVEL_TO_HEX
    from state.channel_bands import CHANNEL_FREQ_MHZ, CHANNEL_BANDWIDTH_MHZ

    WORST_CASE_MS = RESPONSE_TIMEOUT_MS * RETRY_MAX_ATTEMPTS + 1500
    QUERY_WORST_CASE_MS = QUERY_TIMEOUT_MS * QUERY_MAX_ATTEMPTS + 1000
    SLIDER_SETTLE_MS = SLIDER_SEND_DEBOUNCE_MS + 100

    ConfirmDialog.ask = staticmethod(lambda *a, **k: True)

    def make_app_controller(work_dir: str | None = None):
        work_dir = work_dir or tempfile.mkdtemp(prefix="sdr_dry_run_")
        return AppController(
            config=ConfigService(path=os.path.join(work_dir, "config.json")),
            logger=setup_logger(os.path.join(work_dir, "logs")),
        )

    print("=== Run 1: every channel already live at launch, no discovery step ===")
    sdr = FakeSDR(present=True)
    install_fake_dll(sdr)

    restart_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_restart_")
    controller = make_app_controller(restart_work_dir)
    window = MainWindow(controller)
    window.show()

    messages = []
    controller.channels.command_timeout.connect(lambda msg: messages.append(msg))

    check(
        "all 16 controllers live immediately",
        all(controller.channels.controllers.get(a) is not None for a in range(MAX_CHANNELS)),
    )
    check("all 16 channel cards built", len(window._cards) == MAX_CHANNELS)

    card = window._cards[0]
    check("card's display number is address+1 (CH01 for address 0)", card.state.display_number == 1)
    check("initial state: toggle unchecked", not card.toggle.isChecked())
    check("initial state: slider at 0 (Off)", card.slider.value() == 0)
    check("no baseline yet - nothing has ever queried status", controller.channels.states[0].data.mode is None)
    check("toggle is clickable immediately - no arming step needed", card.toggle.isEnabled())
    check("slider starts locked - only unlocks once output is on", not card.slider.isEnabled())

    print("\n=== ON button (single Output ON command) - no confirmed response path, applies optimistically ===")
    card.toggle.click()
    pump(WORST_CASE_MS)
    check("toggle stayed checked (applied optimistically after the retry cycle exhausted)", card.toggle.isChecked())
    check("slider unlocked now that output is on", card.slider.isEnabled())
    check("slider visually resumed to default level 1 (Min) - UI-only sync, no command sent for it", card.slider.value() == 1)
    check("the correct Output ON frame was actually sent", sdr.sent_frames and sdr.sent_frames[-1] == commands.output_on(1))
    check("ON alone doesn't guess Mode/Frequency/Bandwidth - nothing to guess for a bare Output ON", not any("GUESSED" in m for m in messages))
    check("command_timeout fired - nothing can confirm this command yet (see module docstring)", any("UNCONFIRMED" in m for m in messages))
    check(
        "the TX log actually populated - raw_tx used to be a dead signal, never emitted",
        window.logs_panel.list.count() >= 1,
    )
    check(
        "the log's most recent line is CH01's TX, not stale/wrong-channel data",
        "CH01" in window.logs_panel.list.item(window.logs_panel.list.count() - 1).text(),
    )
    messages.clear()

    print("\n=== Drag slider to Max (the actual first Signal Control - CH01's own real band) ===")
    card.slider.setValue(3)
    pump(SLIDER_SETTLE_MS + WORST_CASE_MS)
    expected_max_frame = commands.set_signal(
        1, c.BLIND_DEFAULT_MODE, CHANNEL_FREQ_MHZ[0], CHANNEL_BANDWIDTH_MHZ[0], LEVEL_TO_HEX[3],
    )
    check("toggle still checked (L3 is not off)", card.toggle.isChecked())
    check(
        "the Signal Control frame sent CH01's own real frequency/bandwidth, not a shared guessed default",
        sdr.sent_frames and sdr.sent_frames[-1] == expected_max_frame,
    )
    messages.clear()

    print("\n=== Drag slider to Off (slider -> toggle reactive sync) ===")
    card.slider.setValue(0)
    pump(SLIDER_SETTLE_MS + WORST_CASE_MS)
    check("toggle reactively switched off", not card.toggle.isChecked())
    check("slider re-locks now that output is off again", not card.slider.isEnabled())
    check("the correct Output OFF frame was sent", sdr.sent_frames and sdr.sent_frames[-1] == commands.output_off(1))

    print("\n=== OFF button turned it off - power_code stays whatever the slider last set it to ===")
    card.toggle.click()
    pump(WORST_CASE_MS)
    check("hardware back on (optimistic apply)", card.toggle.isChecked())
    check("slider visually resumed to last non-off level (3, Max) - UI-only", card.slider.value() == 3)
    check("the correct Output ON frame was sent (power_code untouched by ON alone)", sdr.sent_frames and sdr.sent_frames[-1] == commands.output_on(1))

    last_level_before_shutdown = controller.channels.states[0].data.last_level
    print(f"\n=== Shutdown (last_level={last_level_before_shutdown} should persist) ===")
    controller.shutdown()
    window.close()
    pump(50)

    saved = configparser.ConfigParser()
    saved.read(os.path.join(restart_work_dir, "channels.ini"))
    check("channels.ini has CH01's state", saved.has_section("CH01"))
    check(
        "persisted power level matches in-memory value",
        saved.get("CH01", "power", fallback=None) == LEVEL_LABELS[last_level_before_shutdown],
    )

    print("\n=== Run 2: restart, same fake DLL connection still 'plugged in' ===")
    controller2 = make_app_controller(restart_work_dir)
    window2 = MainWindow(controller2)
    window2.show()
    check(
        "restored last_level from config, not the hard-coded default",
        controller2.channels.states[0].data.last_level == last_level_before_shutdown,
    )
    check(
        "restored output_on too - card already shows on before any interaction this run",
        window2._cards[0].toggle.isChecked(),
    )
    window2._cards[0].toggle.click()
    pump(WORST_CASE_MS)
    check("second run's OFF click applies optimistically", not window2._cards[0].toggle.isChecked())
    check("the correct Output OFF frame was sent", sdr.sent_frames and sdr.sent_frames[-1] == commands.output_off(1))
    controller2.shutdown()
    window2.close()
    pump(50)

    print("\n=== Shutdown while a command is still mid-flight (must not crash) ===")
    mid_flight_sdr = FakeSDR(present=True)
    install_fake_dll(mid_flight_sdr)
    controller3 = make_app_controller()
    window3 = MainWindow(controller3)
    window3.show()
    window3._cards[0].toggle.click()
    controller3.shutdown()
    window3.close()
    pump(50)
    check("mid-command shutdown completed without raising", True)

    print("\n=== Command timeout: applies optimistically, still logged as UNCONFIRMED ===")
    timeout_sdr = FakeSDR(present=True)
    install_fake_dll(timeout_sdr)
    controller6 = make_app_controller()
    window6 = MainWindow(controller6)
    window6.show()
    messages6 = []
    controller6.channels.command_timeout.connect(lambda msg: messages6.append(msg))
    window6._cards[0].toggle.click()
    check("toggle flips immediately (optimistic UI, before any confirmation)", window6._cards[0].toggle.isChecked())
    pump(WORST_CASE_MS)
    check("command_timeout fires (no UI banner, but still logged/emitted)", bool(messages6))
    check("timeout message says UNCONFIRMED, not a false confirm", any("UNCONFIRMED" in m for m in messages6))
    check("toggle stays as clicked - applied optimistically", window6._cards[0].toggle.isChecked())
    check("the command was actually sent, even though nothing can confirm it landed", timeout_sdr.sent_frames and timeout_sdr.sent_frames[-1] == commands.output_on(1))
    controller6.shutdown()
    window6.close()
    pump(50)

    print("\n=== resume_output(): dragging the slider from Off sends Output ON, then Signal Control, in order ===")
    print("(the slider is disabled/locked while output is off, so a real user can no longer")
    print(" trigger this from the mouse - this calls setValue() directly, which still fires")
    print(" valueChanged regardless of enabled state, to confirm the underlying logic is")
    print(" still correct even though it's currently unreachable through the real UI)")
    resume_sdr = FakeSDR(present=True)
    install_fake_dll(resume_sdr)
    controller16 = make_app_controller()
    window16 = MainWindow(controller16)
    window16.show()
    check("starts off, as configured", not window16._cards[0].toggle.isChecked())

    window16._cards[0].slider.setValue(2)
    pump(SLIDER_SETTLE_MS + WORST_CASE_MS * 2 + 300)
    expected_resume_signal = commands.set_signal(
        1, c.BLIND_DEFAULT_MODE, CHANNEL_FREQ_MHZ[0], CHANNEL_BANDWIDTH_MHZ[0], LEVEL_TO_HEX[2],
    )
    check(
        "Output ON was sent before Signal Control, in that order",
        commands.output_on(1) in resume_sdr.sent_frames
        and expected_resume_signal in resume_sdr.sent_frames
        and resume_sdr.sent_frames.index(commands.output_on(1)) < resume_sdr.sent_frames.index(expected_resume_signal),
    )
    check("card ends up showing on (optimistic apply of both commands)", window16._cards[0].toggle.isChecked())

    controller16.shutdown()
    window16.close()
    pump(50)

    print("\n=== resume_output() called twice rapidly before the first settles doesn't double-enqueue Output ON ===")
    print("(matches sdr_c's g_last_queued_output dedup - gates on what was last QUEUED,")
    print(" not on state.data.output_on, which hasn't changed yet at this point)")
    dedup_sdr = FakeSDR(present=True)
    install_fake_dll(dedup_sdr)
    controller_dedup = make_app_controller()
    ch_dedup = controller_dedup.channels.controllers[0]
    ch_dedup.resume_output(LEVEL_TO_HEX[1])
    ch_dedup.resume_output(LEVEL_TO_HEX[2])
    pump(WORST_CASE_MS * 3)
    on_count = sum(1 for f in dedup_sdr.sent_frames if f == commands.output_on(1))
    check("exactly one Output ON was sent, not two, across both rapid resume_output() calls", on_count == 1)
    expected_power1 = commands.set_signal(1, c.BLIND_DEFAULT_MODE, CHANNEL_FREQ_MHZ[0], CHANNEL_BANDWIDTH_MHZ[0], LEVEL_TO_HEX[1])
    expected_power2 = commands.set_signal(1, c.BLIND_DEFAULT_MODE, CHANNEL_FREQ_MHZ[0], CHANNEL_BANDWIDTH_MHZ[0], LEVEL_TO_HEX[2])
    check(
        "both Set Power frames still went out (dedup only skips the redundant Output ON)",
        expected_power1 in dedup_sdr.sent_frames and expected_power2 in dedup_sdr.sent_frames,
    )
    controller_dedup.shutdown()
    pump(50)

    print("\n=== Port scheduler: a second channel's command waits its turn, doesn't collide ===")
    print("(channel A holds the port for one attempt at a time, not its whole retry cycle -")
    print(" channel B gets a fair turn as soon as A's current attempt times out)")
    sched_sdr = FakeSDR(present=True)
    install_fake_dll(sched_sdr)
    controller19 = make_app_controller()
    window19 = MainWindow(controller19)
    window19.show()

    window19._cards[0].toggle.click()
    pump(50)

    window19._cards[1].toggle.click()
    pump(200)
    check(
        "channel B hasn't sent anything yet - A's 1st attempt hasn't timed out yet",
        not any(f == commands.output_on(2) for f in sched_sdr.sent_frames),
    )
    check(
        "channel B's controller is queued, not holding the port itself",
        controller19.channels.controllers[1]._awaiting_port,
    )

    pump(RESPONSE_TIMEOUT_MS + 300)
    check(
        "channel B's command actually goes out as soon as A's current attempt releases the port, not after A's whole cycle",
        any(f == commands.output_on(2) for f in sched_sdr.sent_frames),
    )

    pump(WORST_CASE_MS + 500)
    check(
        "channel A's own UI still shows optimistically applied (unconfirmed) once its cycle finally exhausts",
        window19._cards[0].toggle.isChecked(),
    )

    controller19.shutdown()
    window19.close()
    pump(50)

    print("\n=== Port scheduler: Query also waits its turn behind a card's command ===")
    query_wait_sdr = FakeSDR(present=True)
    install_fake_dll(query_wait_sdr)
    controller20 = make_app_controller()
    window20 = MainWindow(controller20)
    window20.show()

    window20._cards[0].toggle.click()
    pump(50)

    query_wait_results = []
    controller20.channels.command_timeout.connect(lambda msg: query_wait_results.append(msg))
    controller20.channels.brute_force_query(2, on=True)
    pump(200)
    check(
        "Query hasn't sent anything yet - channel A's 1st attempt hasn't timed out yet",
        not any(f == commands.output_on(2) for f in query_wait_sdr.sent_frames),
    )
    check("Query produced no result yet (still queued)", not query_wait_results)

    pump(RESPONSE_TIMEOUT_MS + 300)
    check(
        "Query's command actually goes out as soon as channel A's current attempt releases the port, not after A's whole cycle",
        any(f == commands.output_on(2) for f in query_wait_sdr.sent_frames),
    )

    pump(QUERY_WORST_CASE_MS)
    check(
        "Query eventually reports no response - there is no confirmed response path yet (see module docstring)",
        any("no response" in m for m in query_wait_results),
    )

    controller20.shutdown()
    window20.close()
    pump(50)

    print("\n=== A spurious Status-Query-shaped frame must NOT stomp real state ===")
    print("(no checksum in this protocol - collision noise can occasionally parse")
    print(" as a structurally valid frame that was never actually sent. This calls")
    print(" ChannelController.handle_frame() directly - it's still real, unremoved")
    print(" code, exercised in isolation from the transport it doesn't currently")
    print(" have a way to actually receive through)")
    spurious_sdr = FakeSDR(present=True)
    install_fake_dll(spurious_sdr)
    controller8 = make_app_controller()
    window8 = MainWindow(controller8)
    window8.show()
    card8 = window8._cards[0]

    card8.toggle.click()
    pump(100)
    check("output not yet resolved (command still pending)", card8.controller._pending_label is not None)

    spurious = ParsedFrame(
        type=c.TYPE_STATUS_QUERY,
        addr=0,
        buf=bytes([0x00, 0xAA, 0x00, 0x00, 0x03, 0xAB]),
        raw=b"\x7E\x7E\xFF\x00\x06\x00\xAA\x00\x00\x03\xAB\x0A\x0D",
    )
    card8.controller.handle_frame(spurious)
    check(
        "power_code NOT overwritten by the unrequested Status Query frame's bytes",
        controller8.channels.states[0].data.power_code != 0xAB,
    )
    check(
        "mode NOT overwritten either",
        controller8.channels.states[0].data.mode != 0xAA,
    )
    check(
        "the real pending ON command is still tracked (wasn't wiped out by the spurious frame)",
        card8.controller._pending_label is not None,
    )

    pump(WORST_CASE_MS)
    check(
        "the real command still resolves normally afterward (optimistic apply, undisturbed)",
        card8.toggle.isChecked(),
    )

    controller8.shutdown()
    window8.close()
    pump(50)

    print("\n=== Standalone Query (separate from the cards) ===")
    print("(type an address directly, brute-force find the connection, send - there is")
    print(" no confirmed response path yet, so this always ends up reporting no response,")
    print(" same as every other command right now; what's still verified is that the")
    print(" right frame actually goes out and cards/controllers are left untouched)")
    query_sdr = FakeSDR(present=True)
    install_fake_dll(query_sdr)
    controller17 = make_app_controller()
    window17 = MainWindow(controller17)
    window17.show()

    controller_before = controller17.channels.controllers.get(9)
    query_results = []
    controller17.channels.command_timeout.connect(lambda msg: query_results.append(msg))
    controller17.channels.brute_force_query(9, on=True)
    pump(QUERY_WORST_CASE_MS)
    check("the correct Output ON frame was sent for the queried address", commands.output_on(9) in query_sdr.sent_frames)
    check("query eventually reports no response - no confirmed response path yet", any("no response" in m for m in query_results))
    check(
        "Query's own traffic shows in the log too, not just cards'",
        window17.logs_panel.list.count() >= 1,
    )
    check(
        "card 9's toggle stayed put - a standalone query doesn't touch it",
        not window17._cards[9].toggle.isChecked(),
    )
    check(
        "a standalone query doesn't replace any card's controller",
        controller17.channels.controllers.get(9) is controller_before,
    )

    controller17.shutdown()
    window17.close()
    pump(50)

    print("\n=== Waveform dropdown is back (ECM labels: PRN Mode 1-3, CW) ===")
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    import components.password_dialog as pd
    from state.waveforms import WAVEFORM_LABELS

    # Scripted stand-ins for the modal password prompts: each call pops
    # the next scripted list of attempts, tries them in order through the
    # dialog's own on_submit check (exactly what typing + Unlock does),
    # and returns the first accepted one - or None (Cancel) once they run
    # out. set_new just returns its scripted password.
    prompt_log = []
    ask_script = []
    set_new_script = []

    def fake_ask(parent, title, message, ok_text="Unlock", on_submit=None):
        prompt_log.append(("ask", title))
        attempts = ask_script.pop(0) if ask_script else []
        for attempt in attempts:
            ok, _error = on_submit(attempt) if on_submit else (True, None)
            if ok:
                return attempt
        return None

    def fake_set_new(parent, title, message, ok_text="Set Password"):
        prompt_log.append(("set_new", title))
        return set_new_script.pop(0) if set_new_script else None

    pd.PasswordDialog.ask = staticmethod(fake_ask)
    pd.PasswordDialog.set_new = staticmethod(fake_set_new)

    def pick_waveform(card, mode):
        # What a real click on a dropdown item does: the index moves,
        # then activated(index) fires.
        index = card.waveform_combo.findData(mode)
        card.waveform_combo.setCurrentIndex(index)
        card.waveform_combo.activated.emit(index)

    def signal_frame(address, mode, level):
        return commands.set_signal(
            address + 1, mode, CHANNEL_FREQ_MHZ[address], CHANNEL_BANDWIDTH_MHZ[address], LEVEL_TO_HEX[level],
        )

    mode_sdr = FakeSDR(present=True)
    install_fake_dll(mode_sdr)

    mode_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_mode_")
    controller_mode = make_app_controller(mode_work_dir)
    window_mode = MainWindow(controller_mode)
    window_mode.show()
    events = []
    controller_mode.event_logged.connect(events.append)
    card_mode = window_mode._cards[0]

    check("card has a waveform dropdown again", hasattr(card_mode, "waveform_combo"))
    check(
        "dropdown lists ECM's four waveforms in mode-byte order",
        [card_mode.waveform_combo.itemText(i) for i in range(card_mode.waveform_combo.count())]
        == ["PRN Mode 1", "PRN Mode 2", "PRN Mode 3", "CW"],
    )
    check("fresh channel shows PRN Mode 1", card_mode.waveform_combo.currentText() == "PRN Mode 1")

    card_mode.slider.setValue(1)
    pump(SLIDER_SETTLE_MS + WORST_CASE_MS * 2 + 300)
    check(
        "turning a channel on sends PRN Mode 1 (Pseudo Random Noise), never a guessed mode",
        mode_sdr.sent_frames and mode_sdr.sent_frames[-1] == signal_frame(0, c.MODE_WHITE_NOISE, 1),
    )

    before_wheel = card_mode.waveform_combo.currentIndex()
    wheel = QWheelEvent(
        QPointF(5, 5), QPointF(card_mode.waveform_combo.mapToGlobal(QPoint(5, 5))), QPoint(0, 0), QPoint(0, -120),
        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
    )
    QApplication.sendEvent(card_mode.waveform_combo, wheel)
    check(
        "mouse wheel over the dropdown doesn't change the waveform (scrolling the grid is safe)",
        card_mode.waveform_combo.currentIndex() == before_wheel and not prompt_log,
    )

    print("\n=== Protected waveform, older DLL: first use sets the local password ===")
    frames_before = len(mode_sdr.sent_frames)
    set_new_script.append("rack-pass")
    pick_waveform(card_mode, c.MODE_LINEAR_SWEEP)
    pump(WORST_CASE_MS + 300)
    check("no DLL password export -> asked to SET a local password", prompt_log[-1:] == [("set_new", "Set Waveform Password")])
    check("only the password's hash is stored", controller_mode.config.get("waveform_password_hash") not in (None, "", "rack-pass"))
    check(
        "PRN Mode 2 frame sent (mode byte 01, same freq/bw/power)",
        len(mode_sdr.sent_frames) > frames_before and mode_sdr.sent_frames[-1] == signal_frame(0, c.MODE_LINEAR_SWEEP, 1),
    )
    check("dropdown shows PRN Mode 2", card_mode.waveform_combo.currentText() == "PRN Mode 2")
    check("state now holds mode 1", controller_mode.channels.states[0].data.mode == c.MODE_LINEAR_SWEEP)
    check("change logged to the Logs panel", any("CH01: waveform -> PRN Mode 2 (Linear Sweep)" in e for e in events))
    check(
        "event lines reach the Logs panel itself",
        any("PRN Mode 2" in window_mode.logs_panel.list.item(i).text() for i in range(window_mode.logs_panel.list.count())),
    )

    print("\n=== Wrong password, then Cancel: nothing sent, dropdown reverts ===")
    frames_before = len(mode_sdr.sent_frames)
    ask_script.append(["nope", "also-wrong"])
    pick_waveform(card_mode, c.MODE_SINGLE)
    pump(WORST_CASE_MS + 300)
    check("password asked (not set) now that one exists", prompt_log[-1] == ("ask", "Security Authorization Required"))
    check("no frame sent for a denied waveform", len(mode_sdr.sent_frames) == frames_before)
    check("dropdown reverted to PRN Mode 2", card_mode.waveform_combo.currentText() == "PRN Mode 2")
    check("state untouched", controller_mode.channels.states[0].data.mode == c.MODE_LINEAR_SWEEP)
    check(
        "each wrong password logged as a SECURITY ALERT",
        sum("SECURITY ALERT: Access Denied" in e for e in events) == 2,
    )

    print("\n=== Right password: CW goes out ===")
    ask_script.append(["oops", "rack-pass"])
    pick_waveform(card_mode, c.MODE_SINGLE)
    pump(WORST_CASE_MS + 300)
    check("CW frame sent (mode byte 03)", mode_sdr.sent_frames[-1] == signal_frame(0, c.MODE_SINGLE, 1))
    check("dropdown shows CW", card_mode.waveform_combo.currentText() == "CW")

    print("\n=== PRN Mode 1 never asks ===")
    prompts_before = len(prompt_log)
    pick_waveform(card_mode, c.MODE_WHITE_NOISE)
    pump(WORST_CASE_MS + 300)
    check("no password prompt for PRN Mode 1", len(prompt_log) == prompts_before)
    check("PRN Mode 1 frame sent", mode_sdr.sent_frames[-1] == signal_frame(0, c.MODE_WHITE_NOISE, 1))

    print("\n=== Waveform pick + immediate slider move: the pick isn't undone ===")
    ask_script.append(["rack-pass"])
    pick_waveform(card_mode, c.MODE_COMB_SPECTRUM)
    card_mode.slider.setValue(3)
    check("dropdown holds the queued pick while it's in flight", card_mode.waveform_combo.currentText() == "PRN Mode 3")
    pump(SLIDER_SETTLE_MS + WORST_CASE_MS * 3 + 300)
    check(
        "the power frame queued behind it carries PRN Mode 3, not the old mode",
        mode_sdr.sent_frames[-1] == signal_frame(0, c.MODE_COMB_SPECTRUM, 3),
    )
    check("state settled on PRN Mode 3 at High", controller_mode.channels.states[0].data.mode == c.MODE_COMB_SPECTRUM)

    controller_mode.shutdown()
    window_mode.close()
    pump(50)

    print("\n=== Saved waveform comes back on relaunch and is what gets sent ===")
    saved_ini = configparser.ConfigParser()
    saved_ini.read(os.path.join(mode_work_dir, "channels.ini"))
    check("channels.ini kept CH01's waveform", saved_ini.get("CH01", "mode", fallback=None) == c.MODE_NAMES[c.MODE_COMB_SPECTRUM])

    controller_mode2 = make_app_controller(mode_work_dir)
    window_mode2 = MainWindow(controller_mode2)
    window_mode2.show()
    pump(100)
    card_mode2 = window_mode2._cards[0]
    check("restored state mode", controller_mode2.channels.states[0].data.mode == c.MODE_COMB_SPECTRUM)
    check("dropdown shows the restored PRN Mode 3", card_mode2.waveform_combo.currentText() == "PRN Mode 3")
    card_mode2.slider.setValue(2)
    pump(SLIDER_SETTLE_MS + WORST_CASE_MS * 2 + 300)
    check(
        "next power change carries the restored waveform",
        mode_sdr.sent_frames[-1] == signal_frame(0, c.MODE_COMB_SPECTRUM, 2),
    )

    print("\n=== Reset to Default forces PRN Mode 1 + High again ===")
    window_mode2.summary_panel._on_reset_to_default()
    # 16 channels x (Output ON + Signal Control), serialized through the
    # one shared port scheduler - wait for every controller to go idle.
    for _ in range(200):
        pump(100)
        if not any(ctrl._busy for ctrl in controller_mode2.channels.controllers.values()):
            break
    check("Reset to Default sent PRN Mode 1 at High", signal_frame(0, c.MODE_WHITE_NOISE, 3) in mode_sdr.sent_frames[-40:])
    check("dropdown back on PRN Mode 1", card_mode2.waveform_combo.currentText() == "PRN Mode 1")
    check(
        "every channel's state is PRN Mode 1 at High",
        all(st.data.mode == c.MODE_WHITE_NOISE and st.data.power_code == LEVEL_TO_HEX[3]
            for st in controller_mode2.channels.states.values()),
    )

    controller_mode2.shutdown()
    window_mode2.close()
    pump(50)

    print("\n=== ECM's newer DLL: ValidateDllPassword is the authority ===")
    dll_sdr = FakeSDR(present=True, dll_password="dll-secret")
    install_fake_dll(dll_sdr)
    dll_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_dllpw_")
    controller_dll = make_app_controller(dll_work_dir)
    window_dll = MainWindow(controller_dll)
    window_dll.show()
    card_dll = window_dll._cards[4]
    prompts_before = len(prompt_log)
    ask_script.append(["guess"])
    pick_waveform(card_dll, c.MODE_LINEAR_SWEEP)
    pump(WORST_CASE_MS + 300)
    check("DLL path asks straight away (no local set-password step)", prompt_log[prompts_before:] == [("ask", "Security Authorization Required")])
    check("the typed password went to ValidateDllPassword", dll_sdr.password_checks == ["guess"])
    check("rejected by the DLL -> nothing sent, dropdown reverted", not dll_sdr.sent_frames and card_dll.waveform_combo.currentText() == "PRN Mode 1")
    ask_script.append(["dll-secret"])
    pick_waveform(card_dll, c.MODE_LINEAR_SWEEP)
    pump(WORST_CASE_MS + 300)
    check("accepted by the DLL -> CH05 PRN Mode 2 frame sent", dll_sdr.sent_frames and dll_sdr.sent_frames[-1] == commands.set_signal(
        5, c.MODE_LINEAR_SWEEP, CHANNEL_FREQ_MHZ[4], CHANNEL_BANDWIDTH_MHZ[4], LEVEL_TO_HEX[1],
    ))
    check("no local hash written when the DLL is in charge", controller_dll.config.get("waveform_password_hash") is None)

    controller_dll.shutdown()
    window_dll.close()
    pump(50)

    print("\n=== Bulk Actions: one waveform for every selected channel ===")
    bulk_sdr = FakeSDR(present=True)
    install_fake_dll(bulk_sdr)
    bulk_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_bulkwf_")
    controller_bulk = make_app_controller(bulk_work_dir)
    controller_bulk.waveform_auth.set_local_password("rack-pass")
    window_bulk = MainWindow(controller_bulk)
    window_bulk.show()
    bulk_events = []
    controller_bulk.event_logged.connect(bulk_events.append)
    bar = window_bulk.bulk_actions_bar

    def wait_idle(ctrl, max_ms=20000):
        for _ in range(max_ms // 100):
            pump(100)
            if not any(x._busy for x in ctrl.channels.controllers.values()):
                return

    check(
        "Bulk Actions has the same four waveforms",
        [bar.waveform_combo.itemText(i) for i in range(bar.waveform_combo.count())]
        == ["PRN Mode 1", "PRN Mode 2", "PRN Mode 3", "CW"],
    )
    controller_bulk.selection.select_all([0, 1, 2, 3])
    prompts_before = len(prompt_log)
    ask_script.append(["wrong"])
    bar.waveform_combo.setCurrentIndex(bar.waveform_combo.findData(c.MODE_SINGLE))
    bar.waveform_apply_btn.click()
    wait_idle(controller_bulk)
    check("one prompt for the whole batch", len(prompt_log) - prompts_before == 1)
    check("denied batch sends nothing", not bulk_sdr.sent_frames)
    check("denied batch logged as a SECURITY ALERT", any("SECURITY ALERT" in e and "bulk CW" in e for e in bulk_events))

    prompts_before = len(prompt_log)
    ask_script.append(["rack-pass"])
    bar.waveform_apply_btn.click()
    wait_idle(controller_bulk)
    check("still one prompt for the batch, not one per channel", len(prompt_log) - prompts_before == 1)
    check(
        "every selected channel got its own CW frame",
        all(commands.set_signal(a + 1, c.MODE_SINGLE, CHANNEL_FREQ_MHZ[a], CHANNEL_BANDWIDTH_MHZ[a], LEVEL_TO_HEX[1])
            in bulk_sdr.sent_frames for a in range(4)),
    )
    check("unselected channels untouched", controller_bulk.channels.states[4].data.mode is None)
    check(
        "selected cards' dropdowns now show CW",
        all(window_bulk._cards[a].waveform_combo.currentText() == "CW" for a in range(4))
        and window_bulk._cards[4].waveform_combo.currentText() == "PRN Mode 1",
    )

    prompts_before = len(prompt_log)
    bar.waveform_combo.setCurrentIndex(bar.waveform_combo.findData(c.MODE_WHITE_NOISE))
    bar.waveform_apply_btn.click()
    wait_idle(controller_bulk)
    check("bulk PRN Mode 1 needs no password", len(prompt_log) == prompts_before)
    check("bulk PRN Mode 1 applied", all(controller_bulk.channels.states[a].data.mode == c.MODE_WHITE_NOISE for a in range(4)))

    print("\n=== Load Config brings each channel's saved waveform back ===")
    from utils.config_slots import save_config_slot
    import components.config_manager_dialog as cmd
    from PySide6.QtWidgets import QDialog

    # CH01 PRN Mode 2 at Med, CH02 PRN Mode 1 at High, both ON, saved
    # as a config; then everything is put back to PRN Mode 1 / off.
    st = controller_bulk.channels.states
    st[0].update(output_on=True, mode=c.MODE_LINEAR_SWEEP, power_code=LEVEL_TO_HEX[2])
    st[0].data.last_level = 2
    st[1].update(output_on=True, mode=c.MODE_WHITE_NOISE, power_code=LEVEL_TO_HEX[3])
    st[1].data.last_level = 3
    save_config_slot(controller_bulk.config, "Bay A", {0: st[0], 1: st[1]})
    for a in (0, 1):
        st[a].update(output_on=False, mode=c.MODE_WHITE_NOISE)

    class _FakeConfigDialog:
        def __init__(self, parent, app, mode="load"):
            self.result_name = "Bay A"

        def exec(self):
            return QDialog.Accepted

    real_dialog = cmd.ConfigManagerDialog
    cmd.ConfigManagerDialog = _FakeConfigDialog

    bulk_sdr.sent_frames.clear()
    prompts_before = len(prompt_log)
    ask_script.append([])  # Cancel the password prompt
    window_bulk.summary_panel._on_load_config_clicked()
    wait_idle(controller_bulk)
    check("protected saved waveform asks once", len(prompt_log) - prompts_before == 1)
    check("without the password CH01 keeps PRN Mode 1 but still comes ON at Med",
          st[0].data.mode == c.MODE_WHITE_NOISE and st[0].data.output_on
          and bulk_sdr.sent_frames.count(commands.set_signal(1, c.MODE_LINEAR_SWEEP, CHANNEL_FREQ_MHZ[0], CHANNEL_BANDWIDTH_MHZ[0], LEVEL_TO_HEX[2])) == 0)
    check("status says which kept their waveform", "1 kept their current waveform" in window_bulk.summary_panel.status_label.text())

    for a in (0, 1):
        st[a].update(output_on=False)
    bulk_sdr.sent_frames.clear()
    ask_script.append(["rack-pass"])
    window_bulk.summary_panel._on_load_config_clicked()
    wait_idle(controller_bulk)
    check("with the password CH01 is back on PRN Mode 2 at Med",
          st[0].data.mode == c.MODE_LINEAR_SWEEP and st[0].data.power_code == LEVEL_TO_HEX[2]
          and bulk_sdr.sent_frames[-1:] != [] and commands.set_signal(1, c.MODE_LINEAR_SWEEP, CHANNEL_FREQ_MHZ[0], CHANNEL_BANDWIDTH_MHZ[0], LEVEL_TO_HEX[2]) in bulk_sdr.sent_frames)
    check("CH02 back on PRN Mode 1 at High", st[1].data.mode == c.MODE_WHITE_NOISE and st[1].data.power_code == LEVEL_TO_HEX[3])
    check("CH01 card dropdown shows PRN Mode 2", window_bulk._cards[0].waveform_combo.currentText() == "PRN Mode 2")

    cmd.ConfigManagerDialog = real_dialog
    controller_bulk.shutdown()
    window_bulk.close()
    pump(50)

    print("\n=== Spectrum trace follows each channel's real waveform (sdr_c's shapes) ===")
    import components.spectrum_panel as spm
    real_jitter = spm._jitter
    spm._jitter = lambda amplitude: 0
    W, PEAK = 400, 100
    fund_lo, fund_hi = W * 28 // 100, W * 46 // 100
    fund_mid = (fund_lo + fund_hi) // 2
    harm_lo, harm_hi = W * 66 // 100, W * 80 // 100
    harm_mid = (harm_lo + harm_hi) // 2

    def trace(mode):
        return [spm._spectrum_height_pct(mode, px, W, PEAK) for px in range(W)]

    prn, sweep, comb, cw = (trace(m) for m in (c.MODE_WHITE_NOISE, c.MODE_LINEAR_SWEEP, c.MODE_COMB_SPECTRUM, c.MODE_SINGLE))
    check("PRN Mode 1: solid fundamental block", all(v == PEAK - 6 for v in prn[fund_lo:fund_hi + 1]))
    check("PRN Mode 1: 28% second-harmonic block", all(v == 28 for v in prn[harm_lo:harm_hi + 1]))
    check(
        "PRN Mode 2: sawtooth teeth with gaps between them",
        sweep[fund_lo] == PEAK and sweep[fund_lo + 2] == 1 and sweep[fund_lo + 6] == PEAK - 18,
    )
    check("PRN Mode 2: narrow harmonic spike only", sweep[harm_mid] == 16 and sweep[harm_lo] == 1)
    band_lo = fund_lo - W * 4 // 100
    check("PRN Mode 3: comb starts wider than the fundamental", comb[band_lo] == PEAK and prn[band_lo] == 1)
    check("PRN Mode 3: 42% harmonic block", all(v == 42 for v in comb[harm_lo:harm_hi + 1]))
    check(
        "CW: one narrow carrier at full level, nothing else in the band",
        cw[fund_mid] == PEAK and cw[fund_lo] == 1 and sum(v > 1 for v in cw[fund_lo:fund_hi + 1]) == 3,
    )
    check("four waveforms draw four different traces", len({tuple(prn), tuple(sweep), tuple(comb), tuple(cw)}) == 4)
    spm._jitter = real_jitter

    spec_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_spectrum_")
    controller_spec = make_app_controller(spec_work_dir)
    window_spec = MainWindow(controller_spec)
    window_spec.show()
    for a, m in enumerate((c.MODE_WHITE_NOISE, c.MODE_LINEAR_SWEEP, c.MODE_COMB_SPECTRUM, c.MODE_SINGLE)):
        controller_spec.channels.states[a].update(output_on=True, mode=m, power_code=LEVEL_TO_HEX[3])
    spectrum = window_spec.findChild(spm.SpectrumPanel)
    errors_before = len(UNCAUGHT)
    spectrum.plot.set_show_all()
    spectrum.plot.grab()
    for a in range(4):
        spectrum.plot.set_unit(a)
        spectrum.plot.grab()
    check("all-16 grid and every single-channel view paint for every waveform", len(UNCAUGHT) == errors_before)
    controller_spec.shutdown()
    window_spec.close()
    pump(50)

    print("\n=== FL / UL / DL bands (ECM's split-band buttons) ===")
    from state.band_modes import BAND_FULL, BAND_UL, BAND_DL, SPLIT_BANDS

    # Every UL/DL Signal Control frame ECM's transit.dll sends, read out
    # of the DLL itself - tokens X#UL<ch>, X#DL<ch>, plus M2/M3 for PRN
    # Mode 2/3 (no suffix = PRN Mode 1). Power byte is always 00 (High).
    ECM_SPLIT_FRAMES = {
        "X#UL1": "7E 7E 02 01 05 00 02 D5 02 00 0A 0D",
        "X#DL1": "7E 7E 02 01 05 00 03 0C 02 00 0A 0D",
        "X#UL1M2": "7E 7E 02 01 05 01 02 D5 02 00 0A 0D",
        "X#DL1M2": "7E 7E 02 01 05 01 03 0C 02 00 0A 0D",
        "X#UL1M3": "7E 7E 02 01 05 02 02 D5 02 00 0A 0D",
        "X#DL1M3": "7E 7E 02 01 05 02 03 0C 02 00 0A 0D",
        "X#UL2": "7E 7E 02 02 05 00 03 3D 01 00 0A 0D",
        "X#DL2": "7E 7E 02 02 05 00 03 6A 01 00 0A 0D",
        "X#UL2M2": "7E 7E 02 02 05 01 03 3D 01 00 0A 0D",
        "X#DL2M2": "7E 7E 02 02 05 01 03 6A 01 00 0A 0D",
        "X#UL2M3": "7E 7E 02 02 05 02 03 3D 01 00 0A 0D",
        "X#DL2M3": "7E 7E 02 02 05 02 03 6A 01 00 0A 0D",
        "X#UL3": "7E 7E 02 03 05 00 03 79 02 00 0A 0D",
        "X#DL3": "7E 7E 02 03 05 00 03 AE 02 00 0A 0D",
        "X#UL3M2": "7E 7E 02 03 05 01 03 79 02 00 0A 0D",
        "X#DL3M2": "7E 7E 02 03 05 01 03 AE 02 00 0A 0D",
        "X#UL3M3": "7E 7E 02 03 05 02 03 79 02 00 0A 0D",
        "X#DL3M3": "7E 7E 02 03 05 02 03 AE 02 00 0A 0D",
        "X#UL5": "7E 7E 02 05 05 00 06 D3 03 00 0A 0D",
        "X#DL5": "7E 7E 02 05 05 00 07 32 03 00 0A 0D",
        "X#UL5M2": "7E 7E 02 05 05 01 06 D3 03 00 0A 0D",
        "X#DL5M2": "7E 7E 02 05 05 01 07 32 03 00 0A 0D",
        "X#UL5M3": "7E 7E 02 05 05 02 06 D3 03 00 0A 0D",
        "X#DL5M3": "7E 7E 02 05 05 02 07 32 03 00 0A 0D",
        "X#UL6": "7E 7E 02 06 05 00 07 9E 03 00 0A 0D",
        "X#DL6": "7E 7E 02 06 05 00 08 5C 03 00 0A 0D",
        "X#UL6M2": "7E 7E 02 06 05 01 07 9E 03 00 0A 0D",
        "X#DL6M2": "7E 7E 02 06 05 01 08 5C 03 00 0A 0D",
        "X#UL6M3": "7E 7E 02 06 05 02 07 9E 03 00 0A 0D",
        "X#DL6M3": "7E 7E 02 06 05 02 08 5C 03 00 0A 0D",
        "X#UL7": "7E 7E 02 07 05 00 09 06 01 00 0A 0D",
        "X#DL7": "7E 7E 02 07 05 00 09 15 01 00 0A 0D",
        "X#UL7M2": "7E 7E 02 07 05 01 09 06 01 00 0A 0D",
        "X#DL7M2": "7E 7E 02 07 05 01 09 15 01 00 0A 0D",
        "X#UL7M3": "7E 7E 02 07 05 02 09 06 01 00 0A 0D",
        "X#DL7M3": "7E 7E 02 07 05 02 09 15 01 00 0A 0D",
    }
    built_ok = True
    for token, hex_bytes in ECM_SPLIT_FRAMES.items():
        kind, rest = token[2:4], token[4:]
        channel = int(rest.split("M")[0])
        mode = {"": 0, "2": 1, "3": 2}[rest.split("M")[1] if "M" in rest else ""]
        band = BAND_UL if kind == "UL" else BAND_DL
        freq, bw = SPLIT_BANDS[channel - 1][band]
        if commands.set_signal(channel, mode, freq, bw, LEVEL_TO_HEX[3]) != bytes.fromhex(hex_bytes):
            built_ok = False
            print("   mismatch:", token)
    check("all 36 UL/DL frames built byte-for-byte identical to ECM's DLL", built_ok and len(ECM_SPLIT_FRAMES) == 36)

    band_sdr = FakeSDR(present=True)
    install_fake_dll(band_sdr)
    band_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_band_")
    controller_band = make_app_controller(band_work_dir)
    controller_band.waveform_auth.set_local_password("rack-pass")
    window_band = MainWindow(controller_band)
    window_band.show()
    cards_b = window_band._cards
    bst = controller_band.channels.states

    check(
        "band buttons on exactly CH1-3 and CH5-7",
        [a + 1 for a in range(MAX_CHANNELS) if cards_b[a].band_buttons] == [1, 2, 3, 5, 6, 7],
    )
    check("CH1 labelled FL / UL / DL", [b.text() for b in cards_b[0].band_buttons.values()] == ["FL", "UL", "DL"])
    check("CH7 (TDD) labelled FL / T1 / T2", [b.text() for b in cards_b[6].band_buttons.values()] == ["FL", "T1", "T2"])
    check(
        "channel OFF: FL selected, UL/DL greyed out",
        cards_b[0].band_buttons[BAND_FULL].isChecked()
        and not cards_b[0].band_buttons[BAND_UL].isEnabled() and not cards_b[0].band_buttons[BAND_DL].isEnabled(),
    )
    check("card shows the full band range", cards_b[0].freq_label.text() == "703-803 MHz")

    cards_b[0].toggle.click()
    wait_idle(controller_band)
    check("channel ON + PRN Mode 1: UL/DL enabled", cards_b[0].band_buttons[BAND_UL].isEnabled())
    band_sdr.sent_frames.clear()
    cards_b[0].band_buttons[BAND_UL].click()
    check("slider locked the moment UL is picked", not cards_b[0].slider.isEnabled() and cards_b[0].slider.value() == 3)
    wait_idle(controller_band)
    check("CH1 UL sends exactly ECM's X#UL1 frame", band_sdr.sent_frames == [bytes.fromhex(ECM_SPLIT_FRAMES["X#UL1"])])
    check("state: band UL, power High", bst[0].data.band == BAND_UL and bst[0].data.power_code == LEVEL_TO_HEX[3])
    check("card shows the uplink range", cards_b[0].freq_label.text() == "700-750 MHz")
    check("UL button checked, slider still locked after it settles",
          cards_b[0].band_buttons[BAND_UL].isChecked() and not cards_b[0].slider.isEnabled())

    band_sdr.sent_frames.clear()
    ask_script.append(["rack-pass"])
    pick_waveform(cards_b[0], c.MODE_LINEAR_SWEEP)
    wait_idle(controller_band)
    check("waveform change on UL stays on UL: ECM's X#UL1M2", band_sdr.sent_frames == [bytes.fromhex(ECM_SPLIT_FRAMES["X#UL1M2"])])
    band_sdr.sent_frames.clear()
    cards_b[0].band_buttons[BAND_DL].click()
    wait_idle(controller_band)
    check("DL while on PRN Mode 2: ECM's X#DL1M2", band_sdr.sent_frames == [bytes.fromhex(ECM_SPLIT_FRAMES["X#DL1M2"])])

    band_sdr.sent_frames.clear()
    ask_script.append(["rack-pass"])
    pick_waveform(cards_b[0], c.MODE_SINGLE)
    wait_idle(controller_band)
    check(
        "CW drops the channel back to the full band in the same frame",
        band_sdr.sent_frames == [commands.set_signal(1, c.MODE_SINGLE, CHANNEL_FREQ_MHZ[0], CHANNEL_BANDWIDTH_MHZ[0], LEVEL_TO_HEX[3])]
        and bst[0].data.band == BAND_FULL,
    )
    check("on CW: UL/DL greyed out, slider free again",
          not cards_b[0].band_buttons[BAND_UL].isEnabled() and cards_b[0].slider.isEnabled()
          and cards_b[0].band_buttons[BAND_FULL].isChecked())

    pick_waveform(cards_b[0], c.MODE_WHITE_NOISE)
    cards_b[6].toggle.click()
    wait_idle(controller_band)
    band_sdr.sent_frames.clear()
    cards_b[6].band_buttons[BAND_DL].click()
    wait_idle(controller_band)
    check("CH7 T2 sends ECM's X#DL7", band_sdr.sent_frames == [bytes.fromhex(ECM_SPLIT_FRAMES["X#DL7"])])
    band_sdr.sent_frames.clear()
    cards_b[6].band_buttons[BAND_FULL].click()
    wait_idle(controller_band)
    check(
        "FL goes back to the channel's own full band at the current level",
        band_sdr.sent_frames == [commands.set_signal(7, c.MODE_WHITE_NOISE, CHANNEL_FREQ_MHZ[6], CHANNEL_BANDWIDTH_MHZ[6], LEVEL_TO_HEX[3])]
        and cards_b[6].slider.isEnabled(),
    )

    print("\n=== Bands vs Bulk Level, persistence, defaults ===")
    cards_b[1].toggle.click()
    wait_idle(controller_band)
    cards_b[1].band_buttons[BAND_UL].click()
    wait_idle(controller_band)
    controller_band.selection.select_all([1, 2])
    cards_b[2].toggle.click()
    wait_idle(controller_band)
    band_sdr.sent_frames.clear()
    window_band.bulk_actions_bar._on_bulk_level(1)
    wait_idle(controller_band)
    check("Bulk Low skips the UL channel (power stays High)", bst[1].data.power_code == LEVEL_TO_HEX[3] and bst[1].data.band == BAND_UL)
    check("Bulk Low still sets the full-band channel", bst[2].data.power_code == LEVEL_TO_HEX[1])
    check("skip logged", any("skipped CH02" in window_band.logs_panel.list.item(i).text() for i in range(window_band.logs_panel.list.count())))

    controller_band.shutdown()
    window_band.close()
    pump(50)
    band_ini = configparser.ConfigParser()
    band_ini.read(os.path.join(band_work_dir, "channels.ini"))
    check("channels.ini stores the band", band_ini.get("CH02", "band", fallback=None) == "UL" and band_ini.get("CH01", "band", fallback=None) == "FL")

    controller_band2 = make_app_controller(band_work_dir)
    window_band2 = MainWindow(controller_band2)
    window_band2.show()
    pump(100)
    card_b2 = window_band2._cards[1]
    check("band restored on relaunch", controller_band2.channels.states[1].data.band == BAND_UL)
    check("restored card: UL checked, uplink range, slider locked",
          card_b2.band_buttons[BAND_UL].isChecked() and card_b2.freq_label.text() == "819-839 MHz"
          and not card_b2.slider.isEnabled())
    window_band2.summary_panel._on_reset_to_default()
    wait_idle(controller_band2)
    check("Reset to Default puts every channel back on the full band",
          all(st_.data.band == BAND_FULL for st_ in controller_band2.channels.states.values())
          and card_b2.band_buttons[BAND_FULL].isChecked() and card_b2.slider.isEnabled())

    st2 = controller_band2.channels.states
    st2[1].update(band=BAND_UL)
    save_config_slot(controller_band2.config, "Bay A", {1: st2[1]})
    st2[1].update(band=BAND_FULL)
    controller_band2.channels.controllers[1].turn_output_off()
    wait_idle(controller_band2)
    cmd.ConfigManagerDialog = _FakeConfigDialog
    band_sdr.sent_frames.clear()
    window_band2.summary_panel._on_load_config_clicked()
    wait_idle(controller_band2)
    cmd.ConfigManagerDialog = real_dialog
    check("Load Config brings a saved UL band back (ON + ECM's X#UL2 frame)",
          st2[1].data.band == BAND_UL and st2[1].data.output_on
          and band_sdr.sent_frames[-1] == bytes.fromhex(ECM_SPLIT_FRAMES["X#UL2"]))
    controller_band2.shutdown()
    window_band2.close()
    pump(50)

    print("\n=== TX LINK graph + ECM's SendCommandToSDR result codes ===")
    import services.middleware as mw
    from hooks.use_app import TX_HISTORY_LEN

    # dll_send_command(): one SendCommandToSDR call per byte; a refused
    # byte anywhere makes the whole frame's result that first error.
    class _FakeFn:
        def __init__(self, fn):
            self.fn = fn

        def __call__(self, *a):
            return self.fn(*a)

    codes_per_call = []

    def _fake_tokens(hex_in, out, size):
        out.value = hex_in
        return 0

    class _FakeDll:
        CommandTokens = _FakeFn(_fake_tokens)
        SendCommandToSDR = _FakeFn(lambda token, length: codes_per_call.pop(0))

    real_get_dll = mw._get_dll
    mw._get_dll = lambda: _FakeDll()
    codes_per_call[:] = [1, 1, -2, 1, -3]
    check("a refused byte mid-frame makes the frame's result that first error", mw.dll_send_command(b"\x01\x02\x03\x04\x05") == (-2, None))
    codes_per_call[:] = [0, 5]
    check("all bytes accepted -> last call's code", mw.dll_send_command(b"\x01\x02") == (5, None))
    mw._get_dll = real_get_dll
    check(
        "ECM's wording for -1/-2/-3",
        mw.describe_send_result(-1) == "Command Failed: Hardware Disconnected or Write Error (-1)"
        and mw.describe_send_result(-2) == "Command Failed: Parsing Error / Invalid Hex Token (-2)"
        and mw.describe_send_result(-3) == "Command Rejected: Invalid Command String / Channel-Frequency Mismatch (-3)",
    )

    tx_sdr = FakeSDR(present=True, send_return_code=1)
    install_fake_dll(tx_sdr)
    tx_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_tx_")
    controller_tx = make_app_controller(tx_work_dir)
    window_tx = MainWindow(controller_tx)
    window_tx.show()
    tx_events = []
    controller_tx.event_logged.connect(tx_events.append)
    check("TX LINK graph sits in the Logs panel", window_tx.tx_graph.parent() is not None and window_tx.tx_graph.isVisible())

    window_tx._cards[0].toggle.click()
    wait_idle(controller_tx)
    check("accepted send recorded green", list(controller_tx.tx_history) == [(True, 1, 1)])
    check("nothing logged for a normal accepted send", not tx_events)

    tx_sdr.send_return_code = -2
    window_tx._cards[0].toggle.click()
    wait_idle(controller_tx)
    window_tx._cards[0].toggle.click()
    wait_idle(controller_tx)
    check("refused sends recorded red with their code", list(controller_tx.tx_history)[-2:] == [(False, 1, -2), (False, 1, -2)])
    check("the failure is logged once, not on every repeat",
          sum("CH01: Command Failed: Parsing Error / Invalid Hex Token (-2)" in e for e in tx_events) == 1)
    check("graph tooltip names the latest failure", "Parsing Error" in window_tx.tx_graph.toolTip())

    tx_sdr.send_return_code = 0
    window_tx._cards[0].toggle.click()
    wait_idle(controller_tx)
    check("recovery logged", any("CH01: commands accepted again" in e for e in tx_events))

    tx_sdr.present = False
    window_tx._cards[3].toggle.click()
    wait_idle(controller_tx)
    check("no hardware reachable -> red, ECM's -1", controller_tx.tx_history[-1] == (False, 4, -1)
          and any("CH04: Command Failed: Hardware Disconnected or Write Error (-1)" in e for e in tx_events))

    tx_sdr.present = True
    for _ in range(25):
        controller_tx.channels.controllers[5].turn_output_on()
        controller_tx.channels.controllers[5].turn_output_off()
    wait_idle(controller_tx, max_ms=60000)
    check(f"history keeps only the last {TX_HISTORY_LEN} sends", len(controller_tx.tx_history) == TX_HISTORY_LEN)
    errors_before = len(UNCAUGHT)
    window_tx.tx_graph.grab()
    check("graph paints a full history", len(UNCAUGHT) == errors_before)

    controller_tx.shutdown()
    window_tx.close()
    pump(50)

    print("\n=== Uptime History: last 5 ON sessions per channel (ECM) ===")
    import state.channel_state as cs
    import time as _real_time
    from components.uptime_history_dialog import UptimeHistoryDialog, EMPTY_RECORD

    class _FakeClock:
        now = 1000.0

        @staticmethod
        def monotonic():
            return _FakeClock.now

        @staticmethod
        def strftime(fmt):
            return "12/19/2026"

    cs.time = _FakeClock
    hist_sdr = FakeSDR(present=True, send_return_code=1)
    install_fake_dll(hist_sdr)
    hist_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_hist_")
    controller_hist = make_app_controller(hist_work_dir)
    window_hist = MainWindow(controller_hist)
    window_hist.show()
    hst = controller_hist.channels.states
    check("Logs panel has an Uptime History button", window_hist.uptime_history_btn.text() == "Uptime History")

    def run_session(address, seconds):
        window_hist._cards[address].toggle.click()
        wait_idle(controller_hist)
        _FakeClock.now += seconds
        window_hist._cards[address].toggle.click()
        wait_idle(controller_hist)

    run_session(0, 3725)
    check("one OFF -> one record (length, date)", hst[0].data.session_history == [(3725, "12/19/2026")])
    total_before = hst[0].current_uptime_seconds()
    run_session(0, 0.4)
    check("sub-second blips aren't recorded", len(hst[0].data.session_history) == 1)
    for secs in (10, 20, 30, 40, 50):
        run_session(0, secs)
    check("only the last 5 kept, newest first", [r[0] for r in hst[0].data.session_history] == [50, 40, 30, 20, 10])
    check("total uptime still counts every session", abs(hst[0].current_uptime_seconds() - (total_before + 0.4 + 150)) < 1e-6)

    window_hist._cards[2].toggle.click()
    wait_idle(controller_hist)
    _FakeClock.now += 90
    controller_hist.shutdown()
    window_hist.close()
    pump(50)
    check("closing the app while ON ends that session into the history", hst[2].data.session_history == [(90, "12/19/2026")])
    hist_ini = configparser.ConfigParser()
    hist_ini.read(os.path.join(hist_work_dir, "channels.ini"))
    check("history saved to channels.ini", hist_ini.get("CH01", "history1", fallback=None) == "50 12/19/2026"
          and hist_ini.get("CH01", "history5", fallback=None) == "10 12/19/2026")

    controller_hist2 = make_app_controller(hist_work_dir)
    window_hist2 = MainWindow(controller_hist2)
    window_hist2.show()
    check("history restored on relaunch", [r[0] for r in controller_hist2.channels.states[0].data.session_history] == [50, 40, 30, 20, 10])
    check("a channel restored ON starts a fresh session", controller_hist2.channels.states[2].data.session_history == [(90, "12/19/2026")])
    dialog = UptimeHistoryDialog(window_hist2, controller_hist2.channels)
    t = dialog.table
    check("dialog: 16 rows x 5 records", t.rowCount() == 16 and t.columnCount() == 5)
    check("dialog headers match ECM", t.horizontalHeaderItem(0).text() == "Record 1 (Newest)" and t.horizontalHeaderItem(4).text() == "Record 5 (Oldest)"
          and t.verticalHeaderItem(0).text() == "CH 01")
    check("dialog cells: newest first, empty slots dashed",
          t.item(0, 0).text() == "00:00:50  12/19/2026" and t.item(2, 0).text() == "00:01:30  12/19/2026"
          and t.item(1, 0).text() == EMPTY_RECORD)
    dialog.deleteLater()
    controller_hist2.shutdown()
    window_hist2.close()
    cs.time = _real_time
    pump(50)

    print("\n=== Save Report: ECM's system report as a CSV ===")
    import csv as _csv
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    rep_sdr = FakeSDR(present=True, send_return_code=1)
    install_fake_dll(rep_sdr)
    rep_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_report_")
    controller_rep = make_app_controller(rep_work_dir)
    window_rep = MainWindow(controller_rep)
    window_rep.show()
    window_rep._cards[0].toggle.click()
    wait_idle(controller_rep)
    window_rep._cards[0].band_buttons[BAND_UL].click()
    wait_idle(controller_rep)

    report_path = os.path.join(rep_work_dir, "report.csv")
    shown = []
    real_save_name = QFileDialog.getSaveFileName
    real_info, real_crit = QMessageBox.information, QMessageBox.critical
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (report_path, ""))
    QMessageBox.information = staticmethod(lambda *a, **k: shown.append(("info", a[1])))
    QMessageBox.critical = staticmethod(lambda *a, **k: shown.append(("error", a[1])))
    check("Logs panel has a Save Report button", window_rep.save_report_btn.text() == "Save Report")
    window_rep.save_report_btn.click()
    with open(report_path, encoding="utf-8-sig", newline="") as f:
        rows = list(_csv.reader(f))
    check("report header carries the company name", rows[0] == ["HELIX DEFENSE - System Report"])
    header_index = rows.index(["Channel", "Output", "Waveform", "Band", "Frequency", "Level", "Kill switch",
                               "Total uptime", "Last session", "Last session ended"])
    ch_rows = rows[header_index + 1: header_index + 17]
    check("one row per channel", [r[0] for r in ch_rows] == [f"CH {i:02d}" for i in range(1, 17)])
    check("CH01 row is its real state",
          ch_rows[0][1:6] == ["ON", "PRN Mode 1 (Pseudo Random Noise)", "Uplink", "700-750 MHz", "High"])
    check("an OFF channel reads OFF", ch_rows[1][1] == "OFF" and ch_rows[1][5] == "Off")
    check("Logs panel lines included", ["Log"] in rows and any("band -> Uplink" in r[0] for r in rows if r))
    check("success shown", shown and shown[-1][0] == "info")
    QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (os.path.join(rep_work_dir, "no_such_dir", "r.csv"), ""))
    window_rep.save_report_btn.click()
    check("a failed write is reported, not raised", shown[-1][0] == "error")
    QFileDialog.getSaveFileName = real_save_name
    QMessageBox.information, QMessageBox.critical = real_info, real_crit
    controller_rep.shutdown()
    window_rep.close()
    pump(50)

    print("\n=== Temperature status tiers (ECM's thresholds) ===")
    from state.temp_status import NO_DATA as TEMP_NO_DATA, TIER_COLORS, is_escalation, temp_status
    check("tier boundaries match ECM",
          [temp_status(t) for t in (None, 20.0, 27.9, 28.0, 31.9, 32.0, 34.9, 35.0, 39.9, 40.0, 55.0)]
          == [TEMP_NO_DATA, "OPTIMAL", "OPTIMAL", "NORMAL", "NORMAL", "LOW ALERT", "LOW ALERT",
              "WARNING", "WARNING", "CRITICAL", "CRITICAL"])
    check("ECM's tier colors", TIER_COLORS["CRITICAL"] == "#EF4444" and TIER_COLORS["WARNING"] == "#F97316"
          and TIER_COLORS["LOW ALERT"] == "#F59E0B" and TIER_COLORS["NORMAL"] == "#10B981"
          and TIER_COLORS["OPTIMAL"] == "#38BDF8")
    check("escalation is by severity", is_escalation("NORMAL", "WARNING") and not is_escalation("CRITICAL", "WARNING")
          and is_escalation(TEMP_NO_DATA, "CRITICAL"))

    temp_sdr = FakeSDR(present=True, send_return_code=1)
    install_fake_dll(temp_sdr)
    temp_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_temp_")
    controller_temp = make_app_controller(temp_work_dir)
    window_temp = MainWindow(controller_temp)
    window_temp.show()
    temp_events = []
    controller_temp.event_logged.connect(temp_events.append)
    label = window_temp.summary_panel.temp_status_label
    check("summary shows NO DATA before any reading", label.text() == TEMP_NO_DATA)
    played = controller_temp.audio.played
    played.clear()
    controller_temp._update_temp_status(26.0)
    check("OPTIMAL shown in ECM's color", label.text() == "OPTIMAL" and "#38BDF8" in label.styleSheet())
    check("tier change logged with the reading", any("TEMP STATUS: OPTIMAL (26.0 C average)" in e for e in temp_events))
    controller_temp._update_temp_status(33.0)
    check("LOW ALERT: shown, no alarm sound", label.text() == "LOW ALERT" and "error" not in played)
    controller_temp._update_temp_status(36.0)
    check("rising into WARNING sounds the alarm", label.text() == "WARNING" and played.count("error") == 1)
    n_events = len(temp_events)
    controller_temp._update_temp_status(36.5)
    check("same tier again: no new log line, no repeat sound", len(temp_events) == n_events and played.count("error") == 1)
    controller_temp._update_temp_status(41.0)
    check("rising into CRITICAL sounds again", label.text() == "CRITICAL" and played.count("error") == 2
          and "#EF4444" in label.styleSheet())
    controller_temp._update_temp_status(37.0)
    check("cooling back to WARNING is not an alarm", label.text() == "WARNING" and played.count("error") == 2)
    controller_temp._update_temp_status(None)
    check("sensor gone -> NO DATA", label.text() == TEMP_NO_DATA)

    print("\n=== Alert sounds (ECM's normal / high / error wavs) ===")
    from utils.audio_alerts import SOUND_FILES, AudioAlerts
    check("the three wavs ship in assets/sounds",
          all(os.path.getsize(AudioAlerts.sound_path(k)) > 1000 for k in SOUND_FILES))
    card_t = window_temp._cards[0]
    played.clear()
    card_t.toggle.click()
    wait_idle(controller_temp)
    check("turning a channel on plays 'normal'", played == ["normal"])
    played.clear()
    card_t.slider.setValue(3)
    pump(SLIDER_SETTLE_MS)
    wait_idle(controller_temp)
    check("moving to High plays 'high'", played == ["high"])
    played.clear()
    card_t.slider.setValue(1)
    pump(SLIDER_SETTLE_MS)
    wait_idle(controller_temp)
    check("a lower level plays 'normal'", played == ["normal"])
    played.clear()
    card_t.band_buttons[BAND_UL].click()
    wait_idle(controller_temp)
    check("Uplink (forces High) plays 'high'", played == ["high"])
    played.clear()
    card_t.band_buttons[BAND_FULL].click()
    wait_idle(controller_temp)
    check("back to Full plays 'normal'", played == ["normal"])
    controller_temp.waveform_auth.set_local_password("sound-test")
    ask_script.append(["sound-test"])
    played.clear()
    pick_waveform(card_t, c.MODE_LINEAR_SWEEP)
    wait_idle(controller_temp)
    check("an authorized waveform pick plays 'normal'", played == ["normal"])
    played.clear()
    pick_waveform(card_t, c.MODE_WHITE_NOISE)
    wait_idle(controller_temp)
    check("back to PRN Mode 1 plays 'normal'", played == ["normal"])
    ask_script.append(["wrong"])
    played.clear()
    pick_waveform(card_t, c.MODE_SINGLE)
    check("a refused waveform plays 'error'", "error" in played)
    played.clear()
    window_temp.summary_panel._on_reset_to_default()
    wait_idle(controller_temp)
    check("Reset to Default plays 'high'", "high" in played)
    controller_temp.safety.manual_trip_all()
    wait_idle(controller_temp)
    played.clear()
    card_t.toggle.click()
    check("switching on while tripped plays 'error'", played == ["error"])
    controller_temp.safety.reset_all()
    wait_idle(controller_temp)

    check("title bar has a Sound toggle, on by default",
          window_temp.sound_btn.text() == "Sound: On" and window_temp.sound_btn.isChecked())
    window_temp.sound_btn.click()
    played.clear()
    controller_temp._update_temp_status(45.0)
    card_t.toggle.click()
    wait_idle(controller_temp)
    check("muted: nothing plays", played == [] and window_temp.sound_btn.text() == "Sound: Off")
    controller_temp.shutdown()
    window_temp.close()
    pump(50)
    controller_temp2 = make_app_controller(temp_work_dir)
    check("mute remembered across launches", controller_temp2.audio.enabled is False)
    controller_temp2.audio.set_enabled(True)
    controller_temp2.audio.play("normal")
    check("unmuting plays again", controller_temp2.audio.played == ["normal"])
    controller_temp2.shutdown()
    pump(50)

    print("\n=== Hardware-drop alarm + auto-reconnect watchdog (ECM) ===")
    from hooks.use_watchdog import HEARTBEAT_MS, RECONNECT_MS, CONNECTED, DROPPED, UNKNOWN
    wd_sdr = FakeSDR(present=True, send_return_code=1)
    install_fake_dll(wd_sdr)
    wd_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_watchdog_")
    controller_wd = make_app_controller(wd_work_dir)
    window_wd = MainWindow(controller_wd)
    window_wd.show()
    wd_events = []
    controller_wd.event_logged.connect(wd_events.append)
    wd = controller_wd.watchdog
    card_conn = window_wd.connection_status_card
    check("rack found at startup -> watchdog connected, heartbeat running",
          wd.state == CONNECTED and wd._timer.isActive() and wd._timer.interval() == HEARTBEAT_MS)
    check("card reads Connected, no search line", card_conn.status_label.text() == "Connected"
          and not card_conn.detail_label.isVisible())

    # The heartbeat waits its turn in the channels' port queue.
    blocker = object()
    controller_wd.channels.port_scheduler.acquire(blocker, lambda: None)
    calls_before = wd_sdr.connect_calls
    wd.check()
    check("heartbeat doesn't touch the port while a command holds it", wd_sdr.connect_calls == calls_before)
    controller_wd.channels.port_scheduler.release(blocker)
    check("heartbeat runs as soon as the port is free", wd_sdr.connect_calls == calls_before + 1
          and wd.state == CONNECTED)

    controller_wd.audio.played.clear()
    wd_sdr.present = False
    wd.check()
    check("unplugged -> watchdog reports the drop", wd.state == DROPPED)
    alarm = window_wd._drop_alarm
    check("ECM's alarm box is up (not modal)", alarm is not None and alarm.isVisible()
          and alarm.windowTitle() == "CRITICAL ALARM - HARDWARE DROPPED"
          and alarm.text() == "The physical connection to the hardware has been lost. Auto-reconnect watchdog active."
          and not alarm.isModal())
    check("drop logged with ECM's wording", any("CRITICAL ALARM: Device dropped unexpectedly!" in e for e in wd_events))
    check("drop plays the error tone", controller_wd.audio.played == ["error"])
    check("card shows the dropped link and ECM's search line",
          card_conn.status_label.text() == "Link Dropped" and card_conn.detail_label.isVisible()
          and card_conn.detail_label.text() == "Searching for hardware...")
    check("reconnect attempts every 5s while dropped", wd._timer.isActive() and wd._timer.interval() == RECONNECT_MS)
    n_events = len(wd_events)
    wd.check()
    check("still gone: no second alarm or log line", len(wd_events) == n_events and controller_wd.audio.played == ["error"])

    wd_sdr.present = True
    pump(RECONNECT_MS + 700)
    check("replugged -> found again by the reconnect timer on its own", wd.state == CONNECTED)
    check("RECONNECT SUCCESS logged", any("RECONNECT SUCCESS: Hardware re-established" in e for e in wd_events))
    check("alarm box closed itself", window_wd._drop_alarm is None and not alarm.isVisible())
    check("card back to Connected", card_conn.status_label.text() == "Connected" and not card_conn.detail_label.isVisible())
    check("back to the slower heartbeat", wd._timer.interval() == HEARTBEAT_MS)
    check("recovery is status only - no channel was switched on by it",
          not any(s.data.output_on for s in controller_wd.channels.states.values()))

    wd_sdr.present = False
    window_wd._cards[0].toggle.click()
    wait_idle(controller_wd)
    pump(100)
    check("a command that finds no hardware gets the drop confirmed right away", wd.state == DROPPED)
    wd_sdr.present = True
    window_wd.connection_status_card.connect_btn.click()
    check("Connect button also clears the alarm", wd.state == CONNECTED and window_wd._drop_alarm is None)
    sent_before = len(wd_sdr.sent_frames)
    window_wd._cards[1].toggle.click()
    wait_idle(controller_wd)
    check("commands go out normally after a reconnect", len(wd_sdr.sent_frames) > sent_before)
    controller_wd.shutdown()
    check("shutdown stops the watchdog", not wd._timer.isActive())
    window_wd.close()
    pump(50)

    absent_sdr = FakeSDR(present=False)
    install_fake_dll(absent_sdr)
    controller_abs = make_app_controller()
    window_abs = MainWindow(controller_abs)
    window_abs.show()
    controller_abs.watchdog.check()
    check("never reached the rack: no alarm, no timer (the launch retry handles that)",
          controller_abs.watchdog.state == UNKNOWN and window_abs._drop_alarm is None
          and not controller_abs.watchdog._timer.isActive())
    controller_abs.shutdown()
    window_abs.close()

    off_sdr = FakeSDR(present=True)
    install_fake_dll(off_sdr)
    off_dir = tempfile.mkdtemp(prefix="sdr_dry_run_watchdog_off_")
    off_cfg = ConfigService(path=os.path.join(off_dir, "config.json"))
    off_cfg.set("hardware_watchdog", False)
    off_cfg.save()
    controller_off = make_app_controller(off_dir)
    window_off = MainWindow(controller_off)
    check("config hardware_watchdog=false: no recurring checks",
          controller_off.watchdog.state == CONNECTED and not controller_off.watchdog._timer.isActive())
    controller_off.shutdown()
    window_off.close()
    pump(50)

    print("\n=== Single instance (ECM's QLockFile guard) ===")
    from utils.single_instance import acquire_instance_lock, default_lock_path
    lock_dir = tempfile.mkdtemp(prefix="sdr_dry_run_lock_")
    lock_path = os.path.join(lock_dir, "instance.lock")
    first_lock = acquire_instance_lock(lock_path)
    check("first copy gets the lock", first_lock is not None and os.path.exists(lock_path))
    check("a second copy is refused while the first runs", acquire_instance_lock(lock_path) is None)
    first_lock.unlock()
    again = acquire_instance_lock(lock_path)
    check("after the first exits, a new copy starts fine", again is not None)
    again.unlock()
    from PySide6.QtCore import QCoreApplication, QSysInfo
    with open(lock_path, "w") as f:
        # What a copy that crashed leaves behind: a lock owned by a dead process.
        f.write(f"999999\n{QCoreApplication.applicationName()}\n{QSysInfo.machineHostName()}\n")
    stale = acquire_instance_lock(lock_path)
    check("a lock left by a crashed copy is taken over", stale is not None)
    if stale is not None:
        stale.unlock()
    from PySide6.QtCore import QDir
    check("lock lives in the temp folder",
          os.path.normpath(os.path.dirname(default_lock_path())) == os.path.normpath(QDir.tempPath())
          and os.path.basename(default_lock_path()) == "PseudoRandomNoiseController_Instance.lock")

    print("\n=== Editable company name (ECM's click-to-rename wordmark) ===")
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QInputDialog
    co_sdr = FakeSDR(present=True)
    install_fake_dll(co_sdr)
    co_work_dir = tempfile.mkdtemp(prefix="sdr_dry_run_company_")
    controller_co = make_app_controller(co_work_dir)
    window_co = MainWindow(controller_co)
    window_co.show()
    co_events = []
    controller_co.event_logged.connect(co_events.append)
    check("wordmark defaults to HELIX DEFENSE", window_co.company_label.text() == "HELIX DEFENSE")
    default_width = window_co.company_label.width()
    prompts = []
    answer = {"text": None}

    def fake_input_exec(dialog):
        prompts.append((dialog.windowTitle(), dialog.labelText(), dialog.textValue()))
        if answer["text"] is None:
            return QInputDialog.Rejected
        dialog.setTextValue(answer["text"])
        return QInputDialog.Accepted

    real_input_exec = QInputDialog.exec
    QInputDialog.exec = fake_input_exec
    answer["text"] = "  MILITRONIX  "
    QTest.mouseClick(window_co.company_label, Qt.LeftButton)
    check("click opens ECM's Update Name prompt, prefilled",
          prompts and prompts[-1] == ("Update Name", "Enter new Name:", "HELIX DEFENSE"))
    check("new name shown (trimmed) and saved", window_co.company_label.text() == "MILITRONIX"
          and controller_co.config.get("company_name") == "MILITRONIX")
    check("rename logged", any("Company name -> MILITRONIX" in e for e in co_events))
    check("width never changes with the name", window_co.company_label.width() == default_width)
    from utils.system_report import build_system_report
    check("Save Report header uses it", build_system_report(controller_co, [])[0] == ["MILITRONIX - System Report"])
    answer["text"] = None
    QTest.mouseClick(window_co.company_label, Qt.LeftButton)
    check("Cancel keeps the name", window_co.company_label.text() == "MILITRONIX")
    answer["text"] = "X" * 80
    QTest.mouseClick(window_co.company_label, Qt.LeftButton)
    check("very long names are capped at 40 characters", len(controller_co.config.get("company_name")) == 40)
    long_font = window_co.company_label.fitted_font()
    check("a long name shrinks to fit instead of widening the header", long_font.pixelSize() < 18)
    answer["text"] = "   "
    QTest.mouseClick(window_co.company_label, Qt.LeftButton)
    check("an empty name goes back to the default", window_co.company_label.text() == "HELIX DEFENSE")
    answer["text"] = "ACME RF"
    QTest.mouseClick(window_co.company_label, Qt.LeftButton)
    window_co._on_theme_toggle_requested()
    check("survives a theme toggle rebuild", window_co.company_label.text() == "ACME RF")
    window_co._on_theme_toggle_requested()
    QInputDialog.exec = real_input_exec
    controller_co.shutdown()
    window_co.close()
    pump(50)
    controller_co2 = make_app_controller(co_work_dir)
    window_co2 = MainWindow(controller_co2)
    check("remembered across launches", window_co2.company_label.text() == "ACME RF")
    controller_co2.shutdown()
    window_co2.close()
    pump(50)

    print("\n=== Uncaught exceptions during the run ===")
    check("no uncaught exceptions in any Qt slot", len(UNCAUGHT) == 0)
    for tb in UNCAUGHT:
        print(tb)

    print(f"\n{'=' * 60}")
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S):")
        for f in FAILURES:
            print(f"  - {f}")
        sys.exit(1)
    else:
        print("All checks passed.")
        sys.exit(0)


if __name__ == "__main__":
    main()
