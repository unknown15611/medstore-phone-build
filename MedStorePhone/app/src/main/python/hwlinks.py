"""MedStore hardware links: barcode scanner input over TCP and COM (serial), plus COM output.
Stdlib only. Windows is the target OS; the POSIX branches exist so the code can be tested on Linux."""
import glob, ipaddress, os, queue, re, select, socket, subprocess, sys, threading, time

_NT = os.name == "nt"
_NOWIN = 0x08000000
_IDLE = 0.4

def com_path(name):
    """'COM12' or 'com3' -> r'\\\\.\\COM12' on Windows; unchanged elsewhere."""
    n = str(name).strip()
    if not _NT or n.startswith("\\\\.\\"):
        return name if not _NT else n
    return "\\\\.\\" + n.upper()

def list_com_ports():
    try:
        if _NT:
            out = subprocess.run(["reg", "query", r"HKLM\HARDWARE\DEVICEMAP\SERIALCOMM"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10,
                                 creationflags=_NOWIN).stdout.decode("cp437", "replace")
            ports = {m.group(1).upper() for m in
                     (re.search(r"\b(COM\d+)\s*$", ln.strip(), re.I) for ln in out.splitlines()) if m}
            return sorted(ports, key=lambda p: int(p[3:]))
        pats = ["/dev/ttyUSB*", "/dev/ttyACM*", "/dev/rfcomm*"]
        if sys.platform == "darwin":   # macOS USB-serial adapters: cu.* (callout) devices
            pats += ["/dev/cu.usbserial*", "/dev/cu.usbmodem*", "/dev/cu.wchusbserial*", "/dev/cu.SLAB_USBtoUART*"]
        return [p for pat in pats for p in sorted(glob.glob(pat))]
    except Exception:
        return []

def _posix_raw(fd, baud):
    import termios
    speed = getattr(termios, "B%d" % int(baud), None)
    if speed is None:
        raise OSError("Unsupported baud rate: %s" % baud)
    a = termios.tcgetattr(fd)
    a[0] = a[1] = a[3] = 0
    a[2] = (a[2] & ~(termios.CSIZE | termios.PARENB | termios.CSTOPB | getattr(termios, "CRTSCTS", 0))) \
        | termios.CS8 | termios.CREAD | termios.CLOCAL
    a[4] = a[5] = speed
    a[6][termios.VMIN], a[6][termios.VTIME] = 1, 0
    termios.tcsetattr(fd, termios.TCSANOW, a)

def send_com(name, baud, data):
    """Write bytes (str is cp437) to a COM port, 8N1, no flow control. Returns the byte count."""
    data = data.encode("cp437", errors="replace") if isinstance(data, str) else bytes(data)
    try:
        if _NT:
            n = re.sub(r"^\\\\\.\\", "", str(name).strip()).upper()
            r = subprocess.run(["mode", n + ":", "BAUD=%d" % int(baud), "PARITY=n", "DATA=8", "STOP=1"],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10,
                               creationflags=_NOWIN)
            if r.returncode != 0:
                raise OSError("port not found or busy")
            with open(com_path(name), "wb", buffering=0) as f:
                f.write(data)
                f.flush()
            return len(data)
        fd = os.open(name, os.O_WRONLY | os.O_NOCTTY)
        try:
            _posix_raw(fd, baud)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            import termios
            termios.tcdrain(fd)
        finally:
            os.close(fd)
        return len(data)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        raise OSError("Cannot send to %s: %s" % (name, getattr(e, "strerror", None) or e))

def split_scan_stream(buf):
    """Split bytes at CRLF, CR or LF; returns (non-empty lines, unfinished tail)."""
    parts = re.split(b"\r\n|\r|\n", buf)
    rest = parts.pop()
    return [p.decode("utf-8", errors="replace") for p in parts if p], rest

def clean_line(raw):
    s = "".join(c for c in raw if c.isprintable() or c.isspace()).strip()
    s = re.sub(r"^\][A-Za-z][0-9]", "", s).strip()
    return "" if len(s) > 500 else s

def peer_allowed(addr):
    """5.9: scanner TCP par sirf LAN (private), loopback ya link-local se aane wale connection. Bahar ka IP,
    khaali ya ghalat address: False. IPv6 zone (fe80::1%eth0), [brackets] aur IPv4-mapped (::ffff:10.0.0.5) samajhta hai."""
    s = str(addr or "").strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1]
    s = s.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(s)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_unspecified:
        return False
    return bool(ip.is_loopback or ip.is_link_local or ip.is_private)

class ScanLinks(object):
    def __init__(self, push):
        self._push = push
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads = []
        self._srv = None
        self._clients = 0
        self._st = {}
        self._reset()
    def _reset(self):
        self._st = dict(tcp_port=0, tcp_ok=False, tcp_error="", com_name="", com_ok=False,
                        com_error="", lines=0)
    def _set(self, **kw):
        with self._lock:
            self._st.update(kw)
    def status(self):
        with self._lock:
            return dict(self._st)
    def _emit(self, source, raw):
        code = clean_line(raw)
        if not code:
            return
        with self._lock:
            self._st["lines"] += 1
        try:
            self._push(source, code)
        except Exception:
            pass
    def _spawn(self, fn, *args):
        t = threading.Thread(target=fn, args=args, daemon=True)
        t.start()
        self._threads.append(t)
    def start(self, tcp_port=0, com_name="", baud=9600):
        self.stop()
        self._stop = threading.Event()
        self._reset()
        self._threads = []
        try:
            self._set(tcp_port=int(tcp_port or 0), com_name=com_name or "")
            if tcp_port:
                self._start_tcp(int(tcp_port))
            if com_name:
                self._spawn(self._com_loop, self._stop, com_name, baud)
        except Exception as e:
            self._set(tcp_error=str(e))
    def stop(self):
        self._stop.set()
        srv, self._srv = self._srv, None
        if srv is not None:
            srv.close()
        end = time.time() + 1.0
        for t in self._threads:
            t.join(max(0.0, end - time.time()))
        self._threads = []
        self._set(tcp_ok=False, com_ok=False)
    def _start_tcp(self, port):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("0.0.0.0", port))
            srv.listen(8)
            srv.settimeout(0.5)
        except OSError as e:
            srv.close()
            self._set(tcp_error="Cannot listen on port %d: %s" % (port, e.strerror or e))
            return
        self._srv = srv
        self._set(tcp_ok=True)
        self._spawn(self._accept_loop, srv, self._stop)
    def _accept_loop(self, srv, stop):
        while not stop.is_set():
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            if not peer_allowed(addr[0] if addr else ""):   # 5.9: LAN ke bahar se aaya connection turant band
                conn.close()
                continue
            with self._lock:
                full = self._clients >= 8
                self._clients += 0 if full else 1
            if full:
                conn.close()
                continue
            conn.settimeout(0.5)
            self._spawn(self._client_loop, conn, stop)
    def _client_loop(self, conn, stop):
        def read():
            try:
                return conn.recv(1024)
            except socket.timeout:
                return None
        try:
            self._pump(read, "tcp", stop)
        finally:
            conn.close()
            with self._lock:
                self._clients -= 1
    def _pump(self, read, source, stop):
        """read() returns bytes, None on idle timeout, b"" on EOF. Flushes a partial line after 0.4 s idle."""
        buf, last = b"", time.time()
        while not stop.is_set():
            try:
                chunk = read()
            except OSError:
                break
            if chunk == b"":
                break
            if chunk is None:
                if buf and time.time() - last >= _IDLE:
                    self._emit(source, buf.decode("utf-8", errors="replace"))
                    buf = b""
                continue
            last = time.time()
            lines, buf = split_scan_stream(buf + chunk)
            for ln in lines:
                self._emit(source, ln)
        if buf and not stop.is_set():
            self._emit(source, buf.decode("utf-8", errors="replace"))
    def _com_loop(self, stop, name, baud):
        while not stop.is_set():
            try:
                self._com_once(stop, name, baud)
                if not stop.is_set():
                    raise OSError("port closed")
            except Exception as e:
                self._set(com_ok=False, com_error="%s: %s" % (name, getattr(e, "strerror", None) or e))
            if stop.wait(3.0):
                return
    def _com_once(self, stop, name, baud):
        if _NT:
            # A blocking read(64) cannot be interrupted: stop() only sets the event; the daemon thread ends with the process.
            f = open(com_path(name), "rb", buffering=0)
            q = queue.Queue()

            def reader():
                try:
                    while not stop.is_set():
                        d = f.read(64)
                        q.put(d)
                        if not d:
                            return
                except Exception:
                    q.put(b"")
            threading.Thread(target=reader, daemon=True).start()

            def read():
                try:
                    return q.get(timeout=0.3)
                except queue.Empty:
                    return None
            fd = None
        else:
            fd = os.open(name, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
            try:
                _posix_raw(fd, baud)
            except (OSError, ImportError):
                pass

            def read():
                return os.read(fd, 1024) if select.select([fd], [], [], 0.3)[0] else None
        try:
            self._set(com_ok=True, com_error="")
            self._pump(read, "com", stop)
        finally:
            self._set(com_ok=False)
            if fd is not None:
                os.close(fd)
