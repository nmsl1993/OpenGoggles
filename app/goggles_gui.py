#!/usr/bin/env python3
"""
GogglesRoot — one-click persistent root installer for the DJI Goggles 3 (retail,
ZV902 / E3T). Installs a self-sustaining, reboot-persistent root payload via the
stock upgrade_test saved-command boot path. For use on hardware you own.

MIT License. Built by Sluggy — https://buymeacoffee.com/sluggy

Requires: Python 3, pyusb, pywebview, adb on PATH (or $ADB set).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser

BASE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(BASE)
sys.path.insert(0, PARENT)
IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")

if IS_LINUX:
    # Avoid WebKit2GTK DMA-BUF/GBM blank-window failures on NVIDIA / xrdp / VMs.
    os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")

try:
    import enable_adb as ea
except Exception as e:
    sys.exit(f"Could not import enable_adb.py from {PARENT}: {e}")

try:
    import analog_feature as af
except Exception:
    af = None   # GUI still works; the analog button stays disabled

try:
    import webview
except ImportError:
    hint = "pywebview is required. Install with: pip install pywebview"
    if IS_LINUX:
        hint += (
            "\nOn Linux, run inside a venv with system GTK/WebKit bindings:\n"
            "  python3 -m venv --system-site-packages .venv\n"
            "  .venv/bin/pip install pyusb pywebview"
        )
    sys.exit(hint)

DONATE_URL = "https://buymeacoffee.com/sluggy"
DRIVER_URL = "https://www.dji.com/downloads/softwares/dji-assistant-2-consumer-drones-series"
ARMED_CMD = "/system/bin/sh /cache/upgrade_test/persist.sh # upgrade_test"

PERSIST_SH = """#!/system/bin/sh
# Goggles 3 self-rearming boot persistence + OpenGoggles autostart
# Armed command: /system/bin/sh /cache/upgrade_test/persist.sh # upgrade_test
# sh-prefix is required: SELinux blocks EXEC of cache_file, but read+interpret
# is allowed (sh lives on verity /system).

# 1) Flip SELinux permissive (guarded devmem)
V=$(busybox devmem 0x17B6648 32)
if [ "$V" = "0x01000100" ]; then busybox devmem 0x17B6649 8 0x00; fi

# Immediate evidence of execution
BOOT=$(getprop persist.sys.boot_index)
echo "persist_ran_boot_${BOOT}_$(date +%s)" >> /cache/upgrade_test/persist.log
touch /cache/upgrade_test/persist_proof_ok

# 2) DELAYED re-arm: the loader rm's the block file AFTER system() returns,
# so write the tags from an orphaned background subshell once it has exited.
(
  sleep 8
  CMD="/system/bin/sh /cache/upgrade_test/persist.sh # upgrade_test"
  LEN=$(printf '%s' "$CMD" | busybox wc -c)
  printf '%s' "$CMD" > /cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD
  printf 'upgrade_tag:client_saved_cmd_size\\nvalue:0x%x\\n' "$LEN" > /cache/upgrade_test/upgrade_info
  sync
  echo "rearmed_boot_${BOOT}_$(date +%s)" >> /cache/upgrade_test/persist.log
) &

# 3) OpenGoggles autostart: once the stock UI is up, swap it for the
# mod-loaded UI (loader + display-hook + input-guard; sdr-view/opengoggles
# come from ODJI_MODS_DIR) and pop the menu. Fallback to stock UI if the
# mod launch dies within 10 s.
(
  sleep 25
  ODJI=/data/local/tmp/odji
  [ -f "$ODJI/mods/mod_opengoggles.so" ] || exit 0
  i=0; while ! pidof dji_glasses >/dev/null && [ $i -lt 60 ]; do sleep 1; i=$((i+1)); done
  pidof dji_glasses >/dev/null || exit 0
  setprop dji.glasses_service 0
  kill $(pidof dji_glasses) 2>/dev/null
  i=0; while pidof dji_glasses >/dev/null && [ $i -lt 50 ]; do sleep 0.1; i=$((i+1)); done
  pidof dji_glasses >/dev/null && { kill -9 $(pidof dji_glasses); sleep 1; }
  # Env assignments BEFORE setsid: toybox setsid execs its first arg as the
  # program, so a trailing VAR=value would be exec'd as a filename.
  ODJI_MODS_DIR=$ODJI/mods LD_PRELOAD=$ODJI/libodji_loader.so:$ODJI/mods/mod_display_hook.so:$ODJI/mods/mod_input_guard.so setsid /system/bin/dji_glasses -g -f >> $ODJI/odji-ui.log 2>&1 < /dev/null &
  sleep 10
  if ! pidof dji_glasses >/dev/null; then
    echo "mod_ui_failed_boot_${BOOT} fallback stock" >> /cache/upgrade_test/persist.log
    setsid /system/bin/dji_glasses -g -f >> /cache/upgrade_test/stock-ui.log 2>&1 < /dev/null &
  else
    touch $ODJI/analog-on
    echo "mod_ui_up_boot_${BOOT}" >> /cache/upgrade_test/persist.log
  fi
) &

# 4) ON-DEVICE HOOK BRING-UP: the goggles hook their own Sparrow2 at boot,
# no PC needed. Gated by the marker file (delete /data/local/tmp/odji/
# hook-autostart to disable). Staging is RAM-only: a failed or cancelled
# bring-up leaves stock after a power cycle. Runs after the UI swap settles
# (sleep 55) so the two background phases don't race for USB/agent.
(
  sleep 55
  ODJI=/data/local/tmp/odji
  [ -f "$ODJI/hook-autostart" ] || exit 0
  [ -f "$ODJI/bringup_on.sh" ] || exit 0
  B=$(getprop persist.sys.boot_index)
  /system/bin/sh "$ODJI/bringup_on.sh" >> /cache/upgrade_test/persist.log 2>&1
  echo "bringup_rc_$?_boot_${B}" >> /cache/upgrade_test/persist.log
) &
"""


def find_adb():
    p = os.environ.get("ADB")
    if p and os.path.exists(p):
        return p
    w = shutil.which("adb")
    if w:
        return w
    exe = "adb.exe" if IS_WINDOWS else "adb"
    for c in (os.path.join(BASE, exe),
              os.path.join(PARENT, exe),
              os.path.join(PARENT, "platform-tools", exe)):
        if os.path.exists(c):
            return c
    if IS_WINDOWS:
        # WinGet installs adb outside PATH, under a versioned package dir; the GUI
        # would otherwise silently conclude "no goggles" because adb never runs.
        import glob
        hits = glob.glob(os.path.expandvars(
            r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Google.PlatformTools*"
            r"\platform-tools\adb.exe"))
        if hits:
            return hits[0]
    return "adb"


def adb_available():
    return os.path.isfile(ADB) or shutil.which(ADB) is not None


ADB = find_adb()
window = None
_last_usb_error = ""


def adb_shell(cmd, timeout=20):
    try:
        r = subprocess.run([ADB, "shell", cmd], capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip()
    except Exception:
        return ""


def adb_list():
    try:
        out = subprocess.run([ADB, "devices"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return []
    return [l.split()[0] for l in out.splitlines()[1:]
            if l.strip().endswith("\tdevice") or l.strip().endswith(" device")]


def usb_present():
    try:
        return bool(ea.find_devices())
    except Exception:
        return False


STATUS_CMD = ("[ -f /cache/upgrade_test/persist.sh ] && echo PS_OK; "
              "[ -f /cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD ] && echo BLK_OK; "
              "[ -s /cache/upgrade_test/upgrade_info ] && echo TAG_OK; "
              "getprop persist.sys.boot_index; "
              "tail -n 1 /cache/upgrade_test/persist.log")


def device_check():
    """Return detailed persistence state over adb, or None if adb is offline."""
    if not adb_list():
        return None
    out = adb_shell(STATUS_CMD)
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    st = {"persist_sh": False, "block": False, "tag": False,
          "boot": "", "last_log": ""}
    for l in lines:
        if l == "PS_OK":
            st["persist_sh"] = True
        elif l == "BLK_OK":
            st["block"] = True
        elif l == "TAG_OK":
            st["tag"] = True
        elif l.isdigit():
            st["boot"] = l
        elif l.startswith("persist_ran_boot_") or l.startswith("rearmed_boot_"):
            st["last_log"] = l
    return st


def duml_enable_quiet():
    """Silent auto-enable: bring adb online if goggles are on USB. Returns bool."""
    global _last_usb_error
    if adb_list():
        _last_usb_error = ""
        return True
    dev = None
    ifnum = None
    try:
        devs = ea.find_devices()
        if not devs:
            _last_usb_error = ""
            return False
        cands = ea.select_pipes(devs, 4)
        cands = [c for c in cands if c[2] == ea.EP_OUT and c[3] == ea.EP_IN] or cands
        if not cands:
            return False
        dev, ifnum, epo, epi = cands[0]
        ea.open_pipe(dev, ifnum)
        _last_usb_error = ""
        ok, _ = ea.do_handshake(dev, epo, epi)
        if not ok:
            return False
        try:
            ea.send_enable(dev, epo, epi, 0x64, 0x2711)
        except Exception:
            pass
        if not ea.wait_gone(dev, epi, secs=5):
            return False
        ea.close_pipe(dev, ifnum)
        dev = None
        return ea.watch_adb(ADB, 25)
    except ea.USBAccessError as e:
        _last_usb_error = str(e)
        return False
    except Exception:
        return False
    finally:
        if dev is not None:
            ea.close_pipe(dev, ifnum)


def duml_enable(log):
    """Verbose enable for the install flow."""
    global _last_usb_error
    if adb_list():
        _last_usb_error = ""
        return True, "Already connected"
    devs = ea.find_devices()
    if not devs:
        _last_usb_error = ""
        return False, "Goggles not detected on USB"
    try:
        cands = ea.select_pipes(devs, 4)
    except ea.USBAccessError as e:
        _last_usb_error = str(e)
        return False, str(e)
    cands = [c for c in cands if c[2] == ea.EP_OUT and c[3] == ea.EP_IN] or cands
    if not cands:
        return False, "Goggles detected but the USB pipe is not ready"
    dev, ifnum, epo, epi = cands[0]
    try:
        try:
            ea.open_pipe(dev, ifnum)
        except ea.USBAccessError as e:
            _last_usb_error = str(e)
            return False, str(e)
        except Exception as e:
            return False, f"USB open failed: {e}"
        _last_usb_error = ""
        log("Connecting to goggles...")
        ok, raw = ea.do_handshake(dev, epo, epi)
        if not ok:
            return False, "Goggles are not responding. Make sure they are powered ON and at the home screen."
        log("Connected — enabling access...")
        try:
            ea.send_enable(dev, epo, epi, 0x64, 0x2711)
        except Exception:
            pass
        if not ea.wait_gone(dev, epi, secs=5):
            return False, "Enable command sent but goggles did not switch modes"
    finally:
        ea.close_pipe(dev, ifnum)
    log("Waiting for connection to settle...")
    if not ea.watch_adb(ADB, 25):
        if IS_LINUX:
            return False, f"ADB did not come online. Make sure 'adb' is installed and udev rules are loaded ({ea.LINUX_UDEV_HINT})"
        return False, "Connection failed to come up. Make sure DJI Assistant 2 is installed."
    return True, "Connection ready"


# --- Auto-enable background loop -----------------------------------------------
# Whenever adb is offline while the GUI is open, keep retrying the DUML
# handshake so a power cycle reconnects on its own (the gadget does not
# auto-enumerate at boot). Attempts and outcomes are logged into the console
# card so the user sees progress instead of a stale "No goggles detected".
_auto_lock = threading.Lock()
_auto_in_flight = False
_auto_last_try = 0.0
_auto_state = ""


def _auto_enable_loop():
    global _auto_in_flight, _auto_last_try, _auto_state
    while True:
        try:
            if not adb_list():
                now = time.time()
                if now - _auto_last_try >= 5 and not Api.busy:
                    with _auto_lock:
                        if not _auto_in_flight:
                            _auto_in_flight = True
                            _auto_last_try = now
                    if _auto_in_flight:
                        try:
                            if _auto_state != "trying":
                                _auto_state = "trying"
                                log("adb is offline - retrying the DUML "
                                    "handshake automatically...")
                                emit({"t": "showconsole"})
                            if duml_enable_quiet():
                                _auto_state = "ok"
                                log("Connection established automatically.")
                            elif _last_usb_error and _auto_state != "perm":
                                _auto_state = "perm"
                                log(_last_usb_error)
                            elif not _last_usb_error and _auto_state != "hinted":
                                _auto_state = "hinted"
                                log("Handshake not connecting. Make sure the "
                                    "goggles are powered ON at the home screen "
                                    "and plugged in via USB.")
                        finally:
                            with _auto_lock:
                                _auto_in_flight = False
            else:
                _auto_state = ""
        except Exception:
            pass
        time.sleep(3)


class Api:
    busy = False

    def open_donate(self):
        webbrowser.open(DONATE_URL)

    def open_driver(self):
        webbrowser.open(DRIVER_URL)

    def get_status(self):
        try:
            if IS_LINUX and not adb_available():
                return {
                    "state": "error", "usb": False, "detail": None,
                    "err": "adb not found. Install Android platform-tools (e.g. 'sudo apt install adb') and restart."
                }
            adb_on = bool(adb_list())
            usb = False if adb_on else usb_present()
            st = device_check() if adb_on else None
            analog = None
            if adb_on and af is not None:
                try:
                    analog = {"missing": af.missing(),
                              "device": af.device_state(ADB),
                              "fw": af.firmware_info(ADB)}
                except Exception:
                    analog = None
            if adb_on and st is not None:
                rooted = st["persist_sh"] and st["block"] and st["tag"]
                state = "rooted" if rooted else "ready"
                return {"state": state, "usb": True, "detail": st,
                        "analog": analog}
            if usb:
                if _last_usb_error:
                    return {"state": "error", "usb": True, "detail": None,
                            "err": _last_usb_error}
                # USB visible but adb not yet up - auto-enable is trying silently.
                return {"state": "connecting", "usb": True, "detail": None,
                        "analog": None}
            return {"state": "offline", "usb": False, "detail": None,
                    "analog": None}
        except Exception as e:
            return {"state": "error", "usb": False, "detail": None, "err": str(e)}

    def root_goggles(self):
        if Api.busy:
            return {"started": False, "reason": "already running"}
        Api.busy = True
        threading.Thread(target=root_worker, daemon=True).start()
        return {"started": True}

    def install_analog(self):
        if Api.busy:
            return {"started": False, "reason": "already running"}
        if af is None:
            return {"started": False, "reason": "analog module missing"}
        Api.busy = True
        threading.Thread(target=analog_worker, daemon=True).start()
        return {"started": True}

    def unroot_stock(self):
        if Api.busy:
            return {"started": False, "reason": "already running"}
        if af is None:
            return {"started": False, "reason": "analog module missing"}
        Api.busy = True
        threading.Thread(target=unroot_worker, daemon=True).start()
        return {"started": True}


def analog_worker():
    """Thread body for the Install Analog button."""
    try:
        emit({"t": "steps", "titles": af.STEP_TITLES})

        def done(ok, msg):
            emit({"t": "done", "ok": ok, "m": msg,
                  "fw": msg.startswith("FIRMWARE:")})

        af.install(ADB, log, step, done, persist_sh=PERSIST_SH)
    except Exception as e:
        log(f"ERROR: {e}")
        emit({"t": "done", "ok": False, "m": f"Unexpected error: {e}"})
    finally:
        Api.busy = False
        emit({"t": "busy", "b": False})


def unroot_worker():
    """Thread body for the Unroot / Restore Stock button."""
    try:
        emit({"t": "steps", "titles": af.UNROOT_STEP_TITLES})

        def done(ok, msg):
            emit({"t": "done", "ok": ok, "m": msg})

        af.unroot(ADB, log, step, done)
    except Exception as e:
        log(f"ERROR: {e}")
        emit({"t": "done", "ok": False, "m": f"Unexpected error: {e}"})
    finally:
        Api.busy = False
        emit({"t": "busy", "b": False})


def emit(payload):
    try:
        if window is not None:
            window.evaluate_js("uiUpdate(%s)" % json.dumps(payload))
    except Exception:
        pass


def log(msg):
    emit({"t": "log", "m": msg})


def step(i, state, msg=""):
    emit({"t": "step", "i": i, "s": state, "m": msg})


def root_worker():
    try:
        # Step 1: detect goggles
        step(0, "run", "Looking for your goggles...")
        log("Step 1: looking for the goggles on USB...")
        deadline = time.time() + 180
        detected = False
        while time.time() < deadline:
            if adb_list() or usb_present():
                detected = True
                break
            time.sleep(2)
        if not detected:
            step(0, "fail", "No goggles detected — plug them in via USB and power them on")
            emit({"t": "done", "ok": False, "m": "No goggles detected on USB."})
            return
        step(0, "ok", "Goggles detected")
        log("Goggles detected.")

        # Step 2: establish connection
        step(1, "run", "Establishing connection...")
        log("Step 2: establishing connection...")
        deadline = time.time() + 120
        ok, msg = False, ""
        while time.time() < deadline:
            ok, msg = duml_enable(log)
            if ok:
                break
            log(f"  retry: {msg}")
            time.sleep(3)
        if not ok:
            step(1, "fail", msg)
            emit({"t": "done", "ok": False, "m": msg})
            return
        step(1, "ok", "Connection ready")
        log("Connection ready.")

        # Step 3: unlock the device for modification
        step(2, "run", "Unlocking goggles for installation...")
        log("Step 3: disabling security enforcement...")
        v = adb_shell("busybox devmem 0x17B6648 32")
        if v == "0x01000100":
            adb_shell("busybox devmem 0x17B6649 8 0x00")
        enforce = adb_shell("getenforce")
        if enforce not in ("Permissive", "0"):
            step(2, "fail", f"Unlock failed (state: {enforce or 'unknown'})")
            emit({"t": "done", "ok": False, "m": "Could not unlock the goggles for installation."})
            return
        step(2, "ok", "Unlocked")
        log("Unlocked.")

        # Step 4: deploy payload
        step(3, "run", "Installing persistent root payload...")
        log("Step 4: pushing persist.sh to the goggles...")
        tmp = os.path.join(tempfile.gettempdir(), "g3root")
        os.makedirs(tmp, exist_ok=True)
        p_sh = os.path.join(tmp, "persist.sh")
        with open(p_sh, "w", newline="\n") as f:
            f.write(PERSIST_SH)
        adb_shell("mkdir -p /cache/upgrade_test")
        r = subprocess.run([ADB, "push", p_sh, "/cache/upgrade_test/persist.sh"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            step(3, "fail", "Install failed: " + (r.stderr or r.stdout).strip()[:120])
            emit({"t": "done", "ok": False, "m": "Payload install failed."})
            return
        adb_shell("chmod 755 /cache/upgrade_test/persist.sh")
        step(3, "ok", "Payload installed")
        log("Payload installed on the goggles.")

        # Step 5: arm trigger files
        step(4, "run", "Arming auto-start for next boot...")
        log("Step 5: writing boot trigger files...")
        cmd_bytes = ARMED_CMD.encode()
        tag = f"upgrade_tag:client_saved_cmd_size\nvalue:0x{len(cmd_bytes):x}\n"
        p_tag = os.path.join(tmp, "upgrade_info")
        p_blk = os.path.join(tmp, "UP_INFO_BLK_UP_TEST_SAVED_CMD")
        with open(p_tag, "w", newline="\n") as f:
            f.write(tag)
        with open(p_blk, "wb") as f:
            f.write(cmd_bytes)
        for src, dst in ((p_tag, "/cache/upgrade_test/upgrade_info"),
                         (p_blk, "/cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD")):
            r = subprocess.run([ADB, "push", src, dst], capture_output=True, text=True, timeout=30)
            if r.returncode != 0:
                step(4, "fail", "Install failed: " + (r.stderr or r.stdout).strip()[:120])
                emit({"t": "done", "ok": False, "m": "Trigger-file install failed."})
                return
        adb_shell("sync")
        step(4, "ok", "Auto-start armed")
        log("Auto-start armed.")

        # Step 6: reboot
        prev_boot = adb_shell("getprop persist.sys.boot_index")
        step(5, "run", "Rebooting goggles — keep them plugged in...")
        log(f"Step 6: rebooting goggles (this takes about a minute)...")
        try:
            subprocess.run([ADB, "shell", "sync; echo b > /proc/sysrq-trigger"],
                           capture_output=True, text=True, timeout=10)
        except Exception:
            pass
        time.sleep(40)
        step(5, "ok", "Reboot triggered")

        # Step 7: verify
        step(6, "run", "Waiting for goggles to boot and verifying...")
        log("Step 7: waiting for the goggles to come back online...")
        deadline = time.time() + 150
        ok = False
        while time.time() < deadline:
            ok, msg = duml_enable(log)
            if ok:
                break
            time.sleep(4)
        if not ok:
            step(6, "fail", "Goggles rebooted but could not reconnect: " + msg)
            emit({"t": "done", "ok": False,
                  "m": "Rebooted, but could not reconnect to verify. "
                       "Keep the goggles plugged in and try again."})
            return
        log("Reconnected after reboot. Verifying payload ran...")
        verified = None
        deadline = time.time() + 60
        while time.time() < deadline:
            st = device_check()
            if st:
                boot = st["boot"]
                ran = boot and (f"persist_ran_boot_{boot}" in st["last_log"] or
                                f"rearmed_boot_{boot}" in st["last_log"])
                armed = st["block"] and st["tag"]
                if ran and armed:
                    verified = st
                    break
                if ran:
                    log("  payload ran this boot; waiting for re-arm to land...")
            time.sleep(3)
        if verified is None:
            step(6, "fail", "Root could not be verified after reboot")
            emit({"t": "done", "ok": False,
                  "m": "Rebooted, but persistence could not be verified."})
            return
        step(6, "ok", f"Persistent root verified (boot #{verified['boot']})")
        log(f"SUCCESS: persist.log shows boot {verified['boot']} executed the payload "
            "and re-armed for the next boot.")
        emit({"t": "done", "ok": True,
              "m": f"Persistent root installed and verified (boot #{verified['boot']}). "
                   "Your goggles are now permanently rooted — it survives every power cycle."})
    except Exception as e:
        log(f"ERROR: {e}")
        emit({"t": "done", "ok": False, "m": f"Unexpected error: {e}"})
    finally:
        Api.busy = False
        emit({"t": "busy", "b": False})


HTML = r"""
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
  :root {
    --bg: #0b0e14; --card: #131722; --card2: #0f131d;
    --border: #232a3b; --text: #e6e9f0; --dim: #8b93a7;
    --green: #22c55e; --green2: #16a34a; --amber: #f59e0b;
    --blue: #3b82f6; --red: #ef4444; --coffee: #ffdd00;
  }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body {
    background: radial-gradient(1200px 600px at 70% -10%, #16233b 0%, var(--bg) 55%);
    color: var(--text); font-family: "Segoe UI", system-ui, sans-serif;
    min-height: 100vh; display: flex; flex-direction: column;
  }
  .wrap { width: 100%; max-width: 860px; margin: 0 auto; padding: 28px 32px 20px; flex: 1; }
  header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 24px; }
  .logo { display: flex; align-items: center; gap: 12px; }
  .logo .mark {
    width: 42px; height: 42px; border-radius: 12px; flex: none;
    background: linear-gradient(135deg, #3b82f6, #22c55e);
    display: flex; align-items: center; justify-content: center;
    font-size: 22px; font-weight: 800; color: #fff;
    box-shadow: 0 4px 18px rgba(59,130,246,.35);
  }
  .logo h1 { font-size: 21px; letter-spacing: .3px; }
  .logo .sub { font-size: 12px; color: var(--dim); margin-top: 2px; }
  .donate {
    background: var(--coffee); color: #1a1a1a; border: none; cursor: pointer;
    font-weight: 700; font-size: 13px; padding: 10px 16px; border-radius: 10px;
    display: flex; align-items: center; gap: 8px;
    box-shadow: 0 3px 14px rgba(255,221,0,.25); transition: transform .12s;
  }
  .donate:hover { transform: translateY(-1px); }
  .card {
    background: linear-gradient(180deg, var(--card), var(--card2));
    border: 1px solid var(--border); border-radius: 16px; padding: 22px 24px;
    margin-bottom: 18px;
  }
  .status-row { display: flex; align-items: center; gap: 16px; }
  .dot { width: 16px; height: 16px; border-radius: 50%; background: #4b5563; flex: none;
         box-shadow: 0 0 0 5px rgba(75,85,99,.15); }
  .dot.rooted { background: var(--green); box-shadow: 0 0 0 5px rgba(34,197,94,.15), 0 0 18px rgba(34,197,94,.6); }
  .dot.ready { background: var(--green); box-shadow: 0 0 0 5px rgba(34,197,94,.15); }
  .dot.connecting { background: var(--amber); box-shadow: 0 0 0 5px rgba(245,158,11,.15);
                    animation: pulse 1.2s infinite; }
  .dot.offline { background: #4b5563; }
  .dot.error { background: var(--red); box-shadow: 0 0 0 5px rgba(239,68,68,.15); }
  @keyframes pulse { 0%,100% { box-shadow: 0 0 0 0 rgba(245,158,11,.4); }
                     50% { box-shadow: 0 0 0 6px rgba(245,158,11,0); } }
  .status-title { font-size: 19px; font-weight: 700; }
  .status-sub { font-size: 13px; color: var(--dim); margin-top: 4px; line-height: 1.5; }
  .chips { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 14px; }
  .chip {
    font-size: 12px; padding: 5px 11px; border-radius: 999px;
    background: #1a2030; border: 1px solid var(--border); color: var(--dim);
  }
  .chip.on { color: var(--green); border-color: rgba(34,197,94,.4); }
  .root-btn {
    width: 100%; padding: 16px; font-size: 17px; font-weight: 800; letter-spacing: .4px;
    border: none; border-radius: 14px; cursor: pointer; color: #fff;
    background: linear-gradient(135deg, #22c55e, #15803d);
    box-shadow: 0 6px 24px rgba(34,197,94,.35); transition: transform .12s, opacity .2s;
  }
  .root-btn:hover:not(:disabled) { transform: translateY(-1px); }
  .root-btn:disabled { opacity: .45; cursor: not-allowed; }
  .root-btn.repair { background: linear-gradient(135deg, #3b82f6, #1d4ed8);
                     box-shadow: 0 6px 24px rgba(59,130,246,.3); }
  .analog-btn {
    width: 100%; padding: 16px; font-size: 17px; font-weight: 800;
    letter-spacing: .4px; border: none; border-radius: 14px; cursor: pointer;
    color: #fff; margin-top: 12px;
    background: linear-gradient(135deg, #22d3ee, #0e7490);
    box-shadow: 0 6px 24px rgba(34,211,238,.3);
    transition: transform .12s, opacity .2s;
  }
  .analog-btn:hover:not(:disabled) { transform: translateY(-1px); }
  .analog-btn:disabled { opacity: .45; cursor: not-allowed; }
  .unroot-btn {
    width: 100%; padding: 14px; font-size: 15px; font-weight: 700;
    letter-spacing: .4px; border: 1px solid #7f1d1d; border-radius: 12px;
    cursor: pointer; color: #fca5a5; background: #16090b;
    transition: transform .12s, opacity .2s;
  }
  .unroot-btn:hover:not(:disabled) { background: #2a0d10; }
  .unroot-btn:disabled { opacity: .45; cursor: not-allowed; }
  .card-title { font-size: 15px; font-weight: 800; letter-spacing: .3px;
               margin-bottom: 12px; }
  .guide-banner {
    display: flex; align-items: center; gap: 12px; padding: 12px 14px;
    border-radius: 12px; background: rgba(34, 211, 238, .08);
    border: 1px solid rgba(34, 211, 238, .35); margin-bottom: 14px;
  }
  .kbd {
    display: inline-block; padding: 4px 10px; border-radius: 8px; flex: none;
    background: #1a2030; border: 1px solid var(--border);
    border-bottom-width: 3px; font-size: 12px; font-weight: 700;
    color: var(--text); font-family: Consolas, monospace;
  }
  .guide-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .guide-item {
    padding: 10px 12px; background: #10151f;
    border: 1px solid var(--border); border-radius: 10px;
  }
  .guide-item .tt { font-size: 13px; font-weight: 700; }
  .guide-item .ms { font-size: 12px; color: var(--dim); margin-top: 3px;
                    line-height: 1.45; }
  @media (max-width: 700px) { .guide-grid { grid-template-columns: 1fr; } }
  .hint { font-size: 12.5px; color: var(--dim); margin-top: 10px; text-align: center; line-height: 1.5; }
  .driver-hint {
    margin-top: 12px; padding: 10px 14px; border-radius: 10px;
    background: #10151f; border: 1px solid var(--border);
    font-size: 12.5px; color: var(--dim); text-align: center; line-height: 1.55;
  }
  .driver-hint a { color: var(--blue); text-decoration: underline; cursor: pointer; }
  #stepsCard { display: none; }
  .step { display: flex; align-items: flex-start; gap: 14px; padding: 9px 0; }
  .step .num {
    width: 28px; height: 28px; border-radius: 50%; flex: none;
    display: flex; align-items: center; justify-content: center;
    font-size: 13px; font-weight: 700; background: #1a2030;
    border: 1px solid var(--border); color: var(--dim);
  }
  .step.run .num { border-color: var(--amber); color: var(--amber);
                   animation: pulse 1.2s infinite; }
  .step.ok .num { background: rgba(34,197,94,.15); border-color: var(--green); color: var(--green); }
  .step.fail .num { background: rgba(239,68,68,.15); border-color: var(--red); color: var(--red); }
  .step .tt { font-size: 14px; font-weight: 600; }
  .step .ms { font-size: 12.5px; color: var(--dim); margin-top: 2px; }
  #done {
    display: none; margin-top: 14px; padding: 12px 16px; border-radius: 12px;
    font-size: 14px; font-weight: 600; line-height: 1.5;
  }
  #done.ok { display: block; background: rgba(34,197,94,.12);
             border: 1px solid rgba(34,197,94,.4); color: var(--green); }
  #done.fail { display: block; background: rgba(239,68,68,.1);
               border: 1px solid rgba(239,68,68,.4); color: #fca5a5; }
  #console {
    background: #070a10; border: 1px solid var(--border); border-radius: 12px;
    font-family: Consolas, monospace; font-size: 12px; color: #9aa4bb;
    padding: 12px 14px; height: 140px; overflow-y: auto; margin-top: 16px;
    display: none; white-space: pre-wrap; word-break: break-word;
  }
  footer {
    text-align: center; font-size: 11.5px; color: #5b6274;
    padding: 14px 0 20px; line-height: 1.6;
  }
  footer a { color: #7d8598; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="logo">
      <div class="mark">G3</div>
      <div>
        <h1>Goggles Root</h1>
        <div class="sub">Persistent root installer &mdash; DJI Goggles 3 &middot; by Sluggy</div>
      </div>
    </div>
    <button class="donate" onclick="donate()">&#9749; Donate a small amount to support my work</button>
  </header>

  <div class="card">
    <div class="status-row">
      <div class="dot offline" id="dot"></div>
      <div>
        <div class="status-title" id="stTitle">Checking...</div>
        <div class="status-sub" id="stSub">Detecting your goggles</div>
      </div>
    </div>
    <div class="chips" id="chips"></div>
  </div>

  <div class="card">
    <button class="root-btn" id="rootBtn" onclick="startRoot()" disabled>Root Goggles</button>
    <div class="hint" id="btnHint">Connect your Goggles 3 via USB and power them on.</div>
    <button class="analog-btn" id="analogBtn" onclick="startAnalog()" disabled>Install Analog FPV + OpenGoggles Menu</button>
    <div class="hint" id="analogHint">Unlocks after root: one click installs the analog hook, the OpenGoggles menu and boot autostart.</div>
    <div class="driver-hint" id="driverHint" style="display:none;">
      __DRIVER_HINT__
    </div>
  </div>

  <div class="card" id="stepsCard">
    <div id="steps"></div>
    <div id="done"></div>
    <div id="console"></div>
  </div>

  <div class="card" id="guideCard" style="display:none;">
    <div class="card-title">USING THE MENU</div>
    <div class="guide-banner">
      <span class="kbd">HOLD BACK</span>
      <div class="status-sub" style="margin-top:0;">Opens the OpenGoggles menu on the goggles. A tap on BACK closes it again.</div>
    </div>
    <div class="guide-grid">
      <div class="guide-item"><div class="tt">Navigate</div><div class="ms">UP / DOWN move through rows and zones. On CHANNELS, UP climbs to the band strip (A-X), then to the tabs.</div></div>
      <div class="guide-item"><div class="tt">Tabs &amp; values</div><div class="ms">LEFT / RIGHT switch tabs and tune band, channel and values. The D-PAD L/R setting swaps left and right.</div></div>
      <div class="guide-item"><div class="tt">CHANNELS tab</div><div class="ms">Pick band (A-X) and channel 1-8 with the MHz readout. AUTO SEARCH scans for an active VTX.</div></div>
      <div class="guide-item"><div class="tt">SYSTEM tab</div><div class="ms">MODE / BACK TO DIGITAL rows toggle analog vs digital. Also D-PAD swap, sounds, DVR, stats and mods.</div></div>
      <div class="guide-item"><div class="tt">RADIO tab</div><div class="ms">Antenna, route, gain, standard and fine tune for the receiver chain.</div></div>
      <div class="guide-item"><div class="tt">PICTURE tab</div><div class="ms">Brightness, contrast, saturation, theme, background and presets.</div></div>
    </div>
    <div class="hint" style="text-align:left; margin-top:12px;">The analog hook lives in RAM: after a power cycle the boot payload re-hooks the modem and re-opens the menu automatically.</div>
  </div>

  <div class="card">
    <button class="unroot-btn" id="unrootBtn" onclick="clickUnroot()" disabled>Unroot / Restore Stock</button>
    <div class="hint">Wipes root, the analog install and the boot payload from the goggles. The modem hook is RAM-only: power-cycle afterwards for a fully clean stock state.</div>
  </div>
</div>

<footer>
  Open-source research tool for hardware you own. No warranty &mdash; you are responsible for your own goggles.<br>
  Made by Sluggy &middot; <a href="#" onclick="donate();return false;">buymeacoffee.com/sluggy</a>
</footer>

<script>
const STEP_TITLES = [
  "Detect goggles",
  "Establish connection",
  "Unlock goggles for installation",
  "Install persistent root payload",
  "Arm auto-start for next boot",
  "Reboot goggles",
  "Verify persistent root"
];
let rooted = false, busy = false, offlineCount = 0;
const UNROOT_LABEL = "Unroot / Restore Stock";
let unrootArmed = false, unrootTimer = null;

function renderStatus(s) {
  const dot = document.getElementById("dot");
  const t = document.getElementById("stTitle");
  const sub = document.getElementById("stSub");
  const chips = document.getElementById("chips");
  const btn = document.getElementById("rootBtn");
  const abtn = document.getElementById("analogBtn");
  const ubtn = document.getElementById("unrootBtn");
  document.getElementById("analogHint").textContent =
    "Unlocks after root: one click installs the analog hook, the OpenGoggles menu and boot autostart.";
  const hint = document.getElementById("btnHint");
  const driverHint = document.getElementById("driverHint");
  dot.className = "dot " + s.state;
  chips.innerHTML = "";
  const chip = (txt, on) => {
    const c = document.createElement("div");
    c.className = "chip" + (on ? " on" : ""); c.textContent = txt;
    chips.appendChild(c);
  };
  rooted = false;
  abtn.disabled = true;
  abtn.textContent = "Install Analog FPV + OpenGoggles Menu";
  if (s.state === "rooted") {
    rooted = true;
    t.textContent = "ROOTED";
    t.style.color = "var(--green)";
    const d = s.detail || {};
    sub.textContent = "Your goggles are persistently rooted. The payload runs automatically at every boot.";
    chip("USB connected", true); chip("Root installed", true);
    chip("Auto-start armed", d.block && d.tag);
    if (d.boot) chip("Last boot: #" + d.boot, true);
    const a = s.analog;
    const dev = a && a.device;
    if (dev) {
      chip("Menu installed", dev.mods);
      chip("Hook daemon " + (dev.daemon ? "running" : "idle"), !!dev.daemon);
      chip("Boot autostart", dev.autostart);
    }
    if (a && a.missing && a.missing.length)
      chip("Bundle incomplete: " + a.missing.length, false);
    btn.disabled = busy;
    btn.textContent = "Reinstall / Repair";
    btn.classList.add("repair");
    hint.textContent = "Already rooted. Use this only to repair or redeploy after a factory reset or firmware update.";
    const fw = a && a.fw;
    if (fw && !fw.ok) {
      abtn.disabled = true;
      abtn.textContent = "Firmware update required";
      document.getElementById("analogHint").textContent =
        "Goggles are on build " + (fw.build || "?") + "; analog needs " +
        fw.label + ". Update the firmware with DJI Assistant 2 first, then reinstall.";
      driverHint.style.display = "block";
    } else {
      abtn.disabled = busy;
      abtn.textContent = (dev && dev.mods && dev.daemon)
        ? "Analog installed — reinstall / repair"
        : "Install Analog FPV + OpenGoggles Menu";
      driverHint.style.display = "none";
    }
    offlineCount = 0;
  } else if (s.state === "ready") {
    t.textContent = "Ready to root";
    t.style.color = "var(--green)";
    sub.textContent = "Goggles detected and ready. Click the button below to install persistent root.";
    chip("USB connected", true); chip("Ready", true);
    btn.disabled = busy; btn.textContent = "Root Goggles"; btn.classList.remove("repair");
    hint.textContent = "Click to install persistent root. Takes about 2 minutes.";
    abtn.textContent = "Analog — Requires root first";
    driverHint.style.display = "none";
    offlineCount = 0;
  } else if (s.state === "connecting") {
    t.textContent = "Connecting...";
    t.style.color = "var(--amber)";
    sub.textContent = "Goggles detected on USB. Establishing connection — please wait a moment.";
    chip("USB connected", true);
    btn.disabled = true; btn.textContent = "Root Goggles"; btn.classList.remove("repair");
    hint.textContent = "Connection is being established automatically...";
    driverHint.style.display = "none";
    offlineCount = 0;
  } else if (s.state === "error") {
    t.textContent = "Connection error"; t.style.color = "var(--red)";
    sub.textContent = s.err || "USB driver problem. Make sure DJI Assistant 2 is installed.";
    btn.disabled = true;
    driverHint.style.display = "block";
  } else {
    offlineCount++;
    t.textContent = "No goggles detected"; t.style.color = "var(--text)";
    sub.textContent = "Plug your Goggles 3 in via USB and power them on.";
    chip("USB connected", false);
    btn.disabled = busy; btn.textContent = "Root Goggles"; btn.classList.remove("repair");
    hint.textContent = "Connect your Goggles 3 via USB and power them on.";
    driverHint.style.display = offlineCount >= 3 ? "block" : "none";
  }
  const adev = s.analog && s.analog.device;
  ubtn.disabled = busy || !(rooted || (adev && (adev.mods || adev.autostart)));
  if (!unrootArmed) ubtn.textContent = UNROOT_LABEL;
  const gc = document.getElementById("guideCard");
  if (gc) gc.style.display = (rooted && adev && adev.mods) ? "block" : "none";
}

function pollStatus() {
  if (busy) return;
  pywebview.api.get_status().then(renderStatus).catch(() => {});
}

function buildSteps(titles) {
  const list = titles || STEP_TITLES;
  const box = document.getElementById("steps");
  box.innerHTML = "";
  list.forEach((tt, i) => {
    const row = document.createElement("div");
    row.className = "step"; row.id = "step" + i;
    row.innerHTML = '<div class="num">' + (i + 1) + '</div>' +
                    '<div><div class="tt">' + tt + '</div>' +
                    '<div class="ms" id="stepmsg' + i + '"></div></div>';
    box.appendChild(row);
  });
}

function startRoot() {
  if (busy) return;
  pywebview.api.root_goggles().then(r => {
    if (!r.started) return;
    busy = true;
    document.getElementById("stepsCard").style.display = "block";
    document.getElementById("console").style.display = "block";
    document.getElementById("console").textContent = "";
    const done = document.getElementById("done");
    done.className = ""; done.textContent = "";
    buildSteps();
    document.getElementById("rootBtn").disabled = true;
    document.getElementById("btnHint").textContent = "Working... keep the goggles plugged in and powered on.";
    document.getElementById("stepsCard").scrollIntoView({ behavior: "smooth" });
  });
}

function startAnalog() {
  if (busy) return;
  pywebview.api.install_analog().then(r => {
    if (!r.started) return;
    busy = true;
    document.getElementById("stepsCard").style.display = "block";
    document.getElementById("console").style.display = "block";
    document.getElementById("console").textContent = "";
    const done = document.getElementById("done");
    done.className = ""; done.textContent = "";
    document.getElementById("rootBtn").disabled = true;
    document.getElementById("analogBtn").disabled = true;
    document.getElementById("btnHint").textContent = "Working... keep the goggles plugged in and powered on.";
    document.getElementById("stepsCard").scrollIntoView({ behavior: "smooth" });
  });
}

function clickUnroot() {
  if (busy) return;
  const b = document.getElementById("unrootBtn");
  if (!unrootArmed) {
    /* reset-style two-click confirm: first click arms for 5 s */
    unrootArmed = true;
    b.textContent = "Click again to confirm — wipes the install";
    unrootTimer = setTimeout(() => {
      unrootArmed = false; b.textContent = UNROOT_LABEL;
    }, 5000);
    return;
  }
  clearTimeout(unrootTimer);
  unrootArmed = false;
  b.textContent = UNROOT_LABEL;
  pywebview.api.unroot_stock().then(r => {
    if (!r.started) return;
    busy = true;
    document.getElementById("stepsCard").style.display = "block";
    document.getElementById("console").style.display = "block";
    document.getElementById("console").textContent = "";
    const done = document.getElementById("done");
    done.className = ""; done.textContent = "";
    document.getElementById("rootBtn").disabled = true;
    document.getElementById("analogBtn").disabled = true;
    document.getElementById("unrootBtn").disabled = true;
    document.getElementById("btnHint").textContent = "Working... keep the goggles plugged in and powered on.";
    document.getElementById("stepsCard").scrollIntoView({ behavior: "smooth" });
  });
}

function uiUpdate(p) {
  if (p.t === "showconsole") {
    document.getElementById("stepsCard").style.display = "block";
    document.getElementById("console").style.display = "block";
  } else if (p.t === "steps") {
    buildSteps(p.titles);
  } else if (p.t === "step") {
    const row = document.getElementById("step" + p.i);
    if (!row) return;
    row.className = "step " + p.s;
    document.getElementById("stepmsg" + p.i).textContent = p.m || "";
  } else if (p.t === "log") {
    const c = document.getElementById("console");
    const ts = new Date().toLocaleTimeString();
    c.textContent += "[" + ts + "] " + p.m + "\n";
    c.scrollTop = c.scrollHeight;
  } else if (p.t === "busy") {
    busy = p.b;
  } else if (p.t === "done") {
    busy = false;
    const done = document.getElementById("done");
    done.className = p.ok ? "ok" : "fail";
    done.textContent = p.m;
    if (p.fw) document.getElementById("driverHint").style.display = "block";
    document.getElementById("rootBtn").disabled = false;
    pollStatus();
  }
}

function donate() { pywebview.api.open_donate(); }
function openDriver() { pywebview.api.open_driver(); }

window.addEventListener("pywebviewready", () => {
  pollStatus();
  setInterval(pollStatus, 2500);
});
</script>
</body>
</html>
"""


def _render_html():
    if IS_LINUX:
        driver_hint = (
            'On Linux: install <b>adb</b> and copy <code>linux/99-dji-goggles.rules</code> to '
            '<code>/etc/udev/rules.d/</code>, reload udev, and replug the goggles. '
            'Firmware updates to v01.00.1600 still require '
            '<a onclick="openDriver()">DJI Assistant 2</a>.'
        )
    else:
        driver_hint = (
            'Install <a onclick="openDriver()">DJI Assistant 2</a> — it provides the USB drivers '
            'and the firmware updater (analog requires v01.00.1600).'
        )
    return HTML.replace("__DRIVER_HINT__", driver_hint)


def main():
    global window
    # Start the background auto-enable watcher
    threading.Thread(target=_auto_enable_loop, daemon=True).start()
    window = webview.create_window(
        "Goggles Root \u2014 DJI Goggles 3 persistent root",
        html=_render_html(), js_api=Api(),
        width=940, height=820, min_size=(760, 640),
        background_color="#0b0e14",
    )
    try:
        webview.start()
    except Exception as e:
        if IS_LINUX:
            sys.exit(
                f"Failed to start pywebview GUI on Linux: {e}\n"
                "Install GTK + WebKit2GTK bindings (e.g. Debian/Ubuntu: "
                "sudo apt install python3-gi gir1.2-webkit2-4.1) or PyQt6-WebEngine."
            )
        raise


if __name__ == "__main__":
    main()
