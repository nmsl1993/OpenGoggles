#!/usr/bin/env python3
"""
enable_adb.py - session (temporary) ADB root on a locked retail DJI Goggles 3
(ZV902 / E3T, firmware v01.00.1300). Reconstructed to match the method in
ggurov/dji-goggles3-display-unit retail_root/enable_adb.py (toolya lineage).

What it does:
  - Opens the DJI vendor/diagnostic USB interface (VID 2CA3 / PID 0020, iface 4,
    EP OUT 0x04 / IN 0x85) via libusb (libusb_package backend; works over the
    libusb-win32 driver DJI Assistant installs on MI_03-07).
  - Replays DJI Assistant's DUML init handshake until the goggles answer '</dji>'.
  - Sends DUML cmd_set 0x07 / cmd_id 0x64 / payload 0x01 to flip on adbd (uid 0).
  - Watches for the gadget to re-enumerate as acm,adb and 'adb devices' to go online.

Scope: RUNTIME ONLY. Nothing is written to flash. ADB clears on reboot - re-run
after every power cycle. Persistent OS mods remain blocked (DJI IM*H signing +
dm-verity). This is tinkering on your own hardware.

Exit codes: 0 adb online | 2 no </dji> handshake | 3 no re-enumeration | 4 gadget
switched but adb not visible | 5 usb/setup error.
"""
import argparse, glob, os, struct, subprocess, sys, time

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROC_BITS = struct.calcsize("P") * 8   # 64 or 32
IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")

LINUX_UDEV_HINT = (
    "Install linux/99-dji-goggles.rules into /etc/udev/rules.d/, run "
    "'sudo udevadm control --reload-rules && sudo udevadm trigger', "
    "and replug the goggles."
)


class USBAccessError(PermissionError):
    """Raised when the host OS denies access to the USB device (e.g. missing Linux udev rule)."""


def _is_access_error(err):
    return getattr(err, "errno", None) == 13 or getattr(err, "backend_error_code", None) == -3


def _is_busy_error(err):
    return getattr(err, "errno", None) == 16 or getattr(err, "backend_error_code", None) == -6

VID, PID = 0x2CA3, 0x0020
EP_OUT, EP_IN = 0x04, 0x85
HOST, WMS = 0x2A, 0x1B
CMDSET_WMS = 0x07
EXPECT = b"</dji>"
CANDIDATES = [0x64, 0x65, 0x66, 0x63, 0x67, 0x60, 0x61, 0x62,
              0x68, 0x69, 0x6A, 0x6B, 0x6C, 0x6D, 0x6E, 0x6F]

# ---------------------------------------------------------------- DUML framing
def crc8(data, init=0x77):
    crc = init
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8C if (crc & 1) else (crc >> 1)
    return crc & 0xFF

def crc16(data, init=0x3692):
    crc = init
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if (crc & 1) else (crc >> 1)
    return crc & 0xFFFF

def pack_duml(body, ver=1):
    body = bytes(body)
    total = 4 + len(body) + 2
    len_lo = total & 0xFF
    len_hi = ((ver & 0x3F) << 2) | ((total >> 8) & 0x03)
    hdr = bytes([0x55, len_lo, len_hi])
    hdr += bytes([crc8(hdr)])
    pre = hdr + body
    c16 = crc16(pre)
    return pre + bytes([c16 & 0xFF, (c16 >> 8) & 0xFF])

def make_pkt(dst, cmd_set, cmd_id, payload, ack, seq):
    return pack_duml([HOST, dst, seq & 0xFF, (seq >> 8) & 0xFF, ack,
                      cmd_set, cmd_id] + list(payload))

def handshake_plan():
    plan = [
        [HOST, 0x1F, 0x10, 0x27, 0x40, 0x00, 0x01],
        [HOST, 0x5C, 0x11, 0x27, 0x40, 0x00, 0x51, 0x04],
        [HOST, 0x9C, 0x12, 0x27, 0x42, 0x00, 0x32, 0x00],
        [HOST, 0x9C, 0x13, 0x27, 0x42, 0x00, 0x32, 0x31, 0x31, 0x00, 0x00, 0x00],
    ]
    frames = [pack_duml(b) for b in plan]
    for i in range(24):
        frames.append(pack_duml([HOST, 0xBC, (0x14 + i) & 0xFF, 0x27, 0x40, 0x00,
                                 0x4F, 0x01, 0x00, i, 0x00, 0x00, 0xE8, 0x03, 0x00, 0x00]))
    return frames

def _selftest():
    assert make_pkt(WMS, 7, 0x64, b"\x01", 0x40, 0x2711).hex() == "550e04662a1b112740076401349d"
    assert make_pkt(WMS, 0, 0x01, b"", 0x40, 0x2711).hex() == "550d04332a1b11274000012a51"
    assert handshake_plan()[0].hex() == "550d04332a1f1027400001c24a"
    assert handshake_plan()[4].hex() == "551604fc2abc142740004f0100000000e80300005a6f"

# ---------------------------------------------------------------- USB transport
def _dll_bits(path):
    """PE machine type -> 64 (x64), 32 (x86), or None."""
    try:
        with open(path, "rb") as f:
            f.seek(0x3C); off = struct.unpack("<I", f.read(4))[0]
            f.seek(off + 4); mach = struct.unpack("<H", f.read(2))[0]
        return {0x8664: 64, 0x14C: 32}.get(mach)
    except Exception:
        return None

def _find_libusb0_dll():
    """A libusb0.dll whose bitness matches this Python process. Prefer the copy
    next to the script (the real libusb-win32 user lib); then DJI Assistant's."""
    candidates = [os.path.join(_SCRIPT_DIR, "libusb0.dll")]
    candidates += glob.glob(r"C:\Program Files (x86)\DJI Product\*\DJIEngine\libusb0.dll")
    candidates += glob.glob(r"C:\Program Files\DJI Product\*\DJIEngine\libusb0.dll")
    for c in candidates:
        if os.path.isfile(c) and _dll_bits(c) == _PROC_BITS:
            return c
    return None

_BACKEND = None          # (backend_object, kind_string)

def get_backend():
    """Select a pyusb backend.

    On Windows, prefer libusb0 (libusb-win32) — that is what Zadig / DJI
    Assistant bind to MI_03-07 — then fall back to libusb-1.0 for WinUSB.
    On Linux/macOS, prefer the system libusb-1.0 library, then libusb_package.
    """
    global _BACKEND
    if _BACKEND is not None:
        return _BACKEND
    if IS_WINDOWS:
        dll = _find_libusb0_dll()
        if dll:
            try:
                import usb.backend.libusb0 as lb0
                be = lb0.get_backend(find_library=lambda n, p=dll: p)
                if be is not None:
                    _BACKEND = (be, "libusb0")
                    return _BACKEND
            except Exception:
                pass
        try:
            import libusb_package
            be = libusb_package.get_libusb1_backend()
            if be is not None:
                _BACKEND = (be, "libusb1")
                return _BACKEND
        except Exception:
            pass
        try:
            import usb.backend.libusb1 as lb1
            be = lb1.get_backend()
            if be is not None:
                _BACKEND = (be, "libusb1")
                return _BACKEND
        except Exception:
            pass
    else:
        try:
            import usb.backend.libusb1 as lb1
            be = lb1.get_backend()
            if be is not None:
                _BACKEND = (be, "libusb1")
                return _BACKEND
        except Exception:
            pass
        try:
            import libusb_package
            be = libusb_package.get_libusb1_backend()
            if be is not None:
                _BACKEND = (be, "libusb1")
                return _BACKEND
        except Exception:
            pass
        try:
            import usb.backend.libusb0 as lb0
            be = lb0.get_backend()
            if be is not None:
                _BACKEND = (be, "libusb0")
                return _BACKEND
        except Exception:
            pass
    _BACKEND = (None, "none")
    return _BACKEND

def _usb():
    import usb.core, usb.util
    backend, _ = get_backend()
    return usb.core, usb.util, backend

def find_devices():
    usb_core, _, backend = _usb()
    return list(usb_core.find(find_all=True, idVendor=VID, idProduct=PID, backend=backend))

def select_pipes(devs, iface_pref):
    """Return [(dev, ifnum, ep_out, ep_in), ...] for every device/interface that
    exposes a bulk OUT+IN pair, preferring the canonical MI_04 pipe.

    Under Windows libusb-win32 each vendor interface is a separate device node;
    under Linux libusb-1.0 a single composite device exposes all interfaces.
    """
    import usb.util as u
    cands = []
    access_err = None
    for d in devs:
        try:
            cfg = d.get_active_configuration()
        except Exception as e:
            if _is_access_error(e):
                access_err = e
            continue
        for intf in cfg:
            outs = [e.bEndpointAddress for e in intf
                    if u.endpoint_direction(e.bEndpointAddress) == u.ENDPOINT_OUT]
            ins = [e.bEndpointAddress for e in intf
                   if u.endpoint_direction(e.bEndpointAddress) == u.ENDPOINT_IN]
            if outs and ins:
                cands.append((d, intf.bInterfaceNumber, outs[0], ins[0]))
    if not cands and access_err is not None:
        msg = f"USB permission denied ({access_err})."
        if IS_LINUX:
            msg += " " + LINUX_UDEV_HINT
        raise USBAccessError(msg) from access_err
    pref = [c for c in cands if c[1] == iface_pref and c[2] == EP_OUT and c[3] == EP_IN]
    return pref if pref else cands

def open_pipe(dev, ifnum):
    usb_core, u, _ = _usb()
    _, kind = get_backend()
    if kind != "libusb0":
        # On Linux the kernel already activates the composite configuration;
        # calling set_configuration() unconditionally can fail with EBUSY.
        has_cfg = False
        try:
            has_cfg = dev.get_active_configuration() is not None
        except Exception as e:
            if _is_access_error(e):
                msg = f"USB permission denied ({e})."
                if IS_LINUX:
                    msg += " " + LINUX_UDEV_HINT
                raise USBAccessError(msg) from e
        if not has_cfg:
            try:
                dev.set_configuration()
            except Exception as e:
                if _is_access_error(e):
                    msg = f"USB permission denied ({e})."
                    if IS_LINUX:
                        msg += " " + LINUX_UDEV_HINT
                    raise USBAccessError(msg) from e
        if not IS_WINDOWS:
            try:
                if dev.is_kernel_driver_active(ifnum):
                    dev.detach_kernel_driver(ifnum)
            except (NotImplementedError, Exception):
                pass
    try:
        u.claim_interface(dev, ifnum)
    except Exception as e:
        if _is_access_error(e):
            msg = f"USB permission denied ({e})."
            if IS_LINUX:
                msg += " " + LINUX_UDEV_HINT
            raise USBAccessError(msg) from e
        if not IS_WINDOWS and _is_busy_error(e):
            raise RuntimeError(
                f"USB interface {ifnum} is busy ({e}). Close other tools using the goggles and retry."
            ) from e
        pass


def close_pipe(dev, ifnum=None):
    """Release the claimed interface and dispose pyusb resources cleanly."""
    try:
        _, u, _ = _usb()
    except Exception:
        return
    if ifnum is not None:
        try:
            u.release_interface(dev, ifnum)
        except Exception:
            pass
    try:
        u.dispose_resources(dev)
    except Exception:
        pass

def read_once(dev, epi, size=65536, timeout=60):
    """Return bytes on data, b'' on timeout, None if the pipe/device is gone."""
    import usb.core
    try:
        data = dev.read(epi, size, timeout)
        return bytes(data)
    except usb.core.USBError as e:
        code = getattr(e, "backend_error_code", None)
        if code == -7 or (e.errno in (110, 60)):   # LIBUSB_ERROR_TIMEOUT
            return b""
        return None  # NO_DEVICE / IO / PIPE -> gadget dropped off the bus

def do_handshake(dev, epo, epi):
    acc = b""
    for frame in handshake_plan():
        try:
            dev.write(epo, frame, timeout=300)
        except Exception:
            pass
        chunk = read_once(dev, epi, timeout=60)
        if chunk:
            acc += chunk
            if EXPECT in acc:
                break
    if EXPECT not in acc:
        # drain a little more
        for _ in range(20):
            chunk = read_once(dev, epi, timeout=50)
            if chunk:
                acc += chunk
                if EXPECT in acc:
                    break
    return EXPECT in acc, acc

def send_enable(dev, epo, epi, cmd_id, seq):
    frame = make_pkt(WMS, CMDSET_WMS, cmd_id, b"\x01", 0x40, seq)
    dev.write(epo, frame, timeout=300)
    return read_once(dev, epi, timeout=300)

def wait_gone(dev, epi, secs=5.0):
    """True once a read fails with a non-timeout error (gadget re-enumerating)."""
    end = time.time() + secs
    while time.time() < end:
        r = read_once(dev, epi, timeout=200)
        if r is None:
            return True
    return False

# ---------------------------------------------------------------- adb side
def adb_list(adb):
    try:
        out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return []
    devs = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if line.endswith("\tdevice") or line.endswith(" device"):
            devs.append(line.split()[0])
    return devs

def watch_adb(adb, secs=25):
    end = time.time() + secs
    while time.time() < end:
        if adb_list(adb):
            return True
        time.sleep(2)
    return False

def adb_identity(adb):
    cmd = ("echo uid=$(id -u); "
           "getprop ro.product.model; getprop ro.build.version.incremental; "
           "getprop persist.sys.dji.mp_state 2>/dev/null; "
           "getenforce; getprop ro.boot.mode")
    try:
        out = subprocess.run([adb, "shell", cmd], capture_output=True, text=True, timeout=15).stdout
        print(out.strip())
    except Exception as e:
        print(f"(identity read failed: {e})")

# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Session ADB root for retail DJI Goggles 3")
    ap.add_argument("--enable", action="store_true", help="actually send the enable command")
    ap.add_argument("--scan", action="store_true", help="try cmd_id candidates (needs --enable)")
    ap.add_argument("--wait", type=int, default=0, help="seconds to poll for a live DUML pipe first")
    ap.add_argument("--settle", type=int, default=20, help="seconds to settle after a --wait hit")
    ap.add_argument("--iface", type=int, default=4, help="preferred interface number (default 4)")
    ap.add_argument("--bus", type=int, default=None)
    ap.add_argument("--address", type=int, default=None)
    ap.add_argument("--adb", default=None, help="path to adb (else $ADB, else PATH)")
    args = ap.parse_args()

    _selftest()
    adb = args.adb or __import__("os").environ.get("ADB") or "adb"

    if adb_list(adb):
        print("Refusing: adb already lists a device. Goggles may already be rooted this session.")
        return 0

    devs = find_devices()
    if not devs:
        print("No DJI Goggles 3 (VID 2CA3:0020) found on USB.")
        return 5

    try:
        cands = select_pipes(devs, args.iface)
    except USBAccessError as e:
        print(f"USB open failed: {e}")
        return 5
    cands = [c for c in cands if c[2] == EP_OUT and c[3] == EP_IN] or cands
    if args.bus is not None:
        cands = [c for c in cands if c[0].bus == args.bus and
                 (args.address is None or c[0].address == args.address)] or cands
    if not cands:
        print("Found DJI vendor nodes but none expose the MI_04 bulk pipe (EP 0x04/0x85).")
        if IS_LINUX:
            print(f"Check udev permissions ({LINUX_UDEV_HINT}) and ensure goggles are at the UI.")
        else:
            print("Check that MI_04 is bound to libusb-win32 (Zadig) and goggles are at the UI.")
        return 5
    if len(cands) > 1:
        print(f"{len(cands)} candidate pipes match - pass --bus/--address to pick one:")
        for d, ifn, o, i in cands:
            print(f"  bus {d.bus} addr {d.address} iface#{ifn} (EP 0x{o:02x}/0x{i:02x})")
        return 5

    dev, ifnum, epo, epi = cands[0]
    try:
        open_pipe(dev, ifnum)
    except Exception as e:
        print(f"USB open failed: {e}")
        close_pipe(dev, ifnum)
        return 5
    print(f"Opened VID 2CA3:0020 node bus {dev.bus} addr {dev.address}, interface {ifnum}, "
          f"EP OUT 0x{epo:02x} / IN 0x{epi:02x} (backend: {get_backend()[1]})")

    try:
        if args.wait:
            print(f"Polling up to {args.wait}s for a live DUML pipe...")
            end = time.time() + args.wait
            hit = False
            while time.time() < end:
                ok, _ = do_handshake(dev, epo, epi)
                if ok:
                    hit = True
                    break
                time.sleep(1)
            if hit:
                print(f"Pipe is live; settling {args.settle}s...")
                time.sleep(args.settle)

        ok, raw = do_handshake(dev, epo, epi)
        if not ok:
            print("No '</dji>' reply to the init handshake.")
            print("  - Goggles must be powered ON and at the normal UI (not charge-only).")
            print(f"  - Got {len(raw)} bytes back: {raw[:64].hex()}")
            return 2
        print("Handshake OK - goggles answered '</dji>'.")

        if not args.enable:
            print("\nDry run complete. Re-run with --enable to send cmd_set 07 / cmd_id 64.")
            return 0

        ids = [0x64] + [c for c in CANDIDATES if c != 0x64] if args.scan else [0x64]
        triggered = False
        for i, cid in enumerate(ids):
            seq = 0x2711 + (i if args.scan else 0)
            print(f"Sending enable: cmd_set 0x07 cmd_id 0x{cid:02x} payload 01 (seq 0x{seq:04x})")
            try:
                send_enable(dev, epo, epi, cid, seq)
            except Exception as e:
                # a write error here can itself mean the gadget already dropped off
                print(f"  write/read raised ({e}) - checking for re-enumeration")
            if wait_gone(dev, epi, secs=5):
                print("  gadget dropped off the bus - enable took.")
                triggered = True
                break
            if args.scan:
                time.sleep(0.2)

        if not triggered:
            print("No cmd_id caused the gadget to re-enumerate.")
            return 3
    finally:
        close_pipe(dev, ifnum)

    print("Waiting for adb to come online (up to 25s)...")
    if not watch_adb(adb, 25):
        print("Gadget switched but 'adb devices' shows nothing after 25s.")
        if IS_LINUX:
            print(f"  Check that 'adb' is installed and udev rules are loaded ({LINUX_UDEV_HINT})")
        else:
            print("  If Windows needs a driver for the new ADB interface, check Device Manager.")
        return 4

    print("\nADB is online. Identity:")
    adb_identity(adb)
    print("\nSession root active. It clears on reboot - re-run after each power cycle.")
    return 0

if __name__ == "__main__":
    sys.exit(main())
