#!/usr/bin/env python3
"""Monitor das internets Claro e Vivo para macOS. Painel: http://127.0.0.1:8787

Mede as duas linhas através do ER605. O roteador manda cada destino sempre pela
mesma linha, e o traceroute confirma por qual modem cada medição saiu. Só usa a
biblioteca padrão.
"""
import json, os, re, sqlite3, subprocess, threading, time, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("MONITOR_DB", os.path.join(HERE, "dados.sqlite"))
PORT = int(os.environ.get("MONITOR_PORT", "8787"))
GATEWAYS = ["192.168.0.1", "192.168.5.1"]  # cabo no ER605; Wi-Fi do Twibi
ROUTER = "192.168.0.1"
LINKS = [
    {"id": "claro", "name": "Claro", "modem": "192.168.10.1", "targets": ["9.9.9.9", "208.67.222.222"], "speed": "apple"},
    {"id": "vivo", "name": "Vivo", "modem": "192.168.15.1", "targets": ["8.8.8.8", "8.8.4.4"], "speed": "arquivo"},
]
MODEMS = {l["modem"] for l in LINKS}
PAUSED = "VPN ligada, medição pausada"
# Servidor de teste da Vultr em São Paulo. O ER605 tem uma rota fixa deste IP pela Vivo.
FILE_HOST, FILE_IP = "sao-br-ping.vultr.com", "216.238.98.118"
FILE_URL = "https://%s/vultr.com.100MB.bin" % FILE_HOST
FILE_STREAMS = 4
# Servidores de teste da Apple em São Paulo. O da Vivo também tem rota fixa no ER605, então
# o teste da Claro usa outro e descarta o resultado se cair no da Vivo.
APPLE_CLARO = "17.253.10.31"
APPLE_VIVO, APPLE_VIVO_NAME = "17.253.10.19", "brsao4-edge-bx-002.aaplimg.com"
INTERVAL = 30          # segundos entre medições de latência
SPEED_EVERY = 1 * 3600  # segundos entre testes de velocidade
OUTAGE_MIN = 2         # medições ruins seguidas para contar como queda

speed_lock = threading.Lock()
route = {"link": None, "candidate": None, "seen": 0}  # linha por onde sai o tráfego comum
speed_now = {l["id"]: threading.Event() for l in LINKS}
state = {l["id"]: {"status": "aguardando", "iface": None, "testing": False, "note": None, "note_up": None, "vpn": False} for l in LINKS}


def db():
    c = sqlite3.connect(DB, timeout=20)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE IF NOT EXISTS medicao(ts INTEGER, link TEXT, up INTEGER, ms REAL, loss REAL, cause TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS speed(ts INTEGER, link TEXT, down REAL, up REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS rota(ts INTEGER, link TEXT)")
    c.execute("CREATE INDEX IF NOT EXISTS i4 ON rota(ts)")
    c.execute("CREATE INDEX IF NOT EXISTS i3 ON medicao(link, ts)")
    c.execute("CREATE INDEX IF NOT EXISTS i2 ON speed(link, ts)")
    return c


def run(cmd, timeout):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def route_iface(target, *options):
    out = run(["/sbin/route", "-n", "get", *options, target], 5)
    found = re.search(r"interface: (\S+)", out)
    return found.group(1) if found else None


def vpn_on():
    """Verdadeiro quando o tráfego comum do Mac sai por um túnel."""
    return (route_iface(LINKS[0]["targets"][0]) or "").startswith(("utun", "ppp", "ipsec", "tun", "tap"))


def find_iface():
    """Devolve (interface ligada na rede de casa ou None, VPN ligada)."""
    found = {}
    for name in run(["/sbin/ifconfig", "-l"], 5).split():
        if name.startswith("en"):
            found.setdefault(run(["/usr/sbin/ipconfig", "getoption", name, "router"], 5).strip(), name)
    names = [found[g] for g in GATEWAYS if g in found]
    vpn = bool(names) and vpn_on()
    if vpn:  # a VPN pode deixar uma das interfaces sem saída própria para a internet
        names = [n for n in names if route_iface(LINKS[0]["targets"][0], "-ifscope", n) == n]
    return (names[0] if names else None), vpn


def ping(iface, target):
    out = run(["/sbin/ping", "-q", "-n", "-b", iface, "-c", "3", "-i", "0.5", "-t", "5", target], 10)
    loss = re.search(r"([\d.]+)% packet loss", out)
    avg = re.search(r"= [\d.]+/([\d.]+)/", out)
    return (float(loss.group(1)) if loss else 100.0), (float(avg.group(1)) if avg else None)


def modem_used(iface, target):
    """Modem por onde o destino saiu, ou None se nenhum apareceu no caminho."""
    for _ in range(2):
        out = run(["/usr/sbin/traceroute", "-n", "-i", iface, "-m", "4", "-q", "1", "-w", "2", target], 12)
        for hop in re.findall(r"(?m)^\s*\d+\s+(\d+\.\d+\.\d+\.\d+)", out):
            if hop in MODEMS:
                return hop
    return None


def note_route(modem):
    """Registra a linha em uso. Só aceita uma troca depois de duas leituras iguais."""
    lid = next(l["id"] for l in LINKS if l["modem"] == modem)
    previous, route["candidate"] = route["candidate"], lid
    if lid != previous:
        return
    route["link"], route["seen"] = lid, time.time()
    con = db()
    con.execute("INSERT INTO rota VALUES(?,?)", (int(time.time()), lid))
    con.commit()
    con.close()


def measure(iface, link, vpn=False):
    """Devolve (up, ms, perda, causa), ou um texto quando não dá para concluir nada."""
    results = [ping(iface, t) for t in link["targets"]]
    loss = sum(r[0] for r in results) / len(results)
    times = [r[1] for r in results if r[1] is not None]
    if loss == 100 and ping(iface, ROUTER)[0] == 100:
        return "falha local"  # Mac, Twibi ou ER605: não é culpa da operadora
    modem = modem_used(iface, link["targets"][0])
    if modem and link is LINKS[0]:  # os destinos da Claro não têm rota própria no ER605
        note_route(modem)
    if modem and modem != link["modem"]:
        return False, None, 100.0, "desviada"
    if loss == 100 and not modem and (vpn or vpn_on()):
        return PAUSED  # os pacotes nem saíram do Mac
    if loss == 100:
        return False, None, loss, "internet" if modem else "modem"
    if not modem:
        return "caminho incerto"
    return True, (sum(times) / len(times) if times else None), loss, None


def network_quality(iface, *options):
    out = run(["/usr/bin/networkQuality", "-c", "-I", iface, *options], 120)
    try:
        d = json.loads(out)
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def mbps(value):
    return value / 1e6 if isinstance(value, (int, float)) and value > 0 else None


def speed_apple(iface):
    """Download e upload da linha principal."""
    for options in (["-s", "-r", APPLE_CLARO], ["-s"]):
        d = network_quality(iface, *options)
        down = mbps(d.get("dl_throughput"))
        if down and d.get("test_endpoint") != APPLE_VIVO_NAME:
            return down, mbps(d.get("ul_throughput"))
    return None


def upload_vivo(iface, link):
    """Devolve (upload ou None, aviso ou None)."""
    if modem_used(iface, APPLE_VIVO) != link["modem"]:
        return None, "falta a rota no ER605"
    d = network_quality(iface, "-d", "-r", APPLE_VIVO)
    up = mbps(d.get("ul_throughput")) if d.get("test_endpoint") == APPLE_VIVO_NAME else None
    return up, None if up else "o último teste falhou"


def speed_file(iface):
    """Download simultâneo de arquivos de teste."""
    cmd = ["/usr/bin/curl", "-4", "-s", "-f", "-o", "/dev/null", "--interface", iface, "--max-time", "25",
           "--resolve", "%s:443:%s" % (FILE_HOST, FILE_IP), "-w", "%{size_download} %{time_total}", FILE_URL]
    outs = [None] * FILE_STREAMS

    def fetch(i):
        outs[i] = run(cmd, 40).split()

    threads = [threading.Thread(target=fetch, args=(i,)) for i in range(FILE_STREAMS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    try:
        size, secs = sum(float(o[0]) for o in outs), max(float(o[1]) for o in outs)
    except (IndexError, ValueError):
        return None
    # Menos de 50 MB indica recusa do servidor, não velocidade da linha.
    return size * 8 / secs / 1e6 if size > 50e6 and secs > 0 else None


def speed_test(iface, link):
    """Devolve (download, upload, aviso do download, aviso do upload)."""
    failed = "o último teste falhou"
    if link["speed"] == "apple":
        down, up = speed_apple(iface) or (None, None)
        return down, up, None if down else failed, None if up else failed
    if modem_used(iface, FILE_IP) == link["modem"]:
        down = speed_file(iface)
        note = None if down else failed
    else:
        down, note = None, "falta a rota no ER605"
    up, note_up = upload_vivo(iface, link)
    return down, up, note, note_up


def worker(link):
    lid, st, con = link["id"], state[link["id"]], db()
    last_wall, settle = 0, True
    next_try = 0
    while True:
        t0 = time.time()
        # Depois de dormir ou trocar de rede, a primeira medição é descartada.
        if t0 - last_wall > INTERVAL * 3:
            settle = True
        last_wall = t0
        iface, st["vpn"] = find_iface()
        if iface != st["iface"]:
            settle = True
        st["iface"] = iface
        if not iface:
            st["status"] = PAUSED if st["vpn"] else "sem medição"
        else:
            result = measure(iface, link, st["vpn"])
            if time.time() - t0 > 60:  # o Mac dormiu no meio da medição
                settle = True
            if settle:
                settle = False
            elif isinstance(result, str):
                st["status"] = result
            else:
                up, ms, loss, cause = result
                con.execute("INSERT INTO medicao VALUES(?,?,?,?,?,?)", (int(t0), lid, int(up), ms, loss, cause))
                con.commit()
                st["status"] = "no ar" if up else "fora do ar"
                forced = speed_now[lid].is_set()
                last = con.execute("SELECT MAX(ts) FROM speed WHERE link=?", (lid,)).fetchone()[0] or 0
                if up and not st["vpn"] and (forced or (time.time() - last >= SPEED_EVERY and time.time() >= next_try)):
                    st["testing"] = True
                    with speed_lock:
                        down, up_speed, st["note"], st["note_up"] = speed_test(iface, link)
                    if down or up_speed:
                        con.execute("INSERT INTO speed VALUES(?,?,?,?)", (int(time.time()), lid, down, up_speed))
                        con.commit()
                    else:
                        next_try = time.time() + 1800
                    st["testing"] = False
                    last_wall = time.time()
                speed_now[lid].clear()
        speed_now[lid].wait(max(1, INTERVAL - (time.time() - t0)))


def keep_running(link):
    """Um erro inesperado vai para erros.log e a medição recomeça, em vez de parar calada."""
    while True:
        try:
            worker(link)
        except Exception:
            traceback.print_exc()
            state[link["id"]]["testing"] = False
            time.sleep(INTERVAL)


def usage(start):
    """Tempo em que cada linha foi a usada: percentual, trechos contínuos e trocas."""
    con = db()
    before = con.execute("SELECT link FROM rota WHERE ts<? ORDER BY ts DESC LIMIT 1", (start,)).fetchone()
    rows = con.execute("SELECT ts,link FROM rota WHERE ts>=? ORDER BY ts, rowid", (start,)).fetchall()
    con.close()
    segments, switches, last = [], [], before[0] if before else None
    for ts, lid in rows:
        if last and lid != last:
            switches.append([ts, lid])
        if segments and segments[-1][2] == lid and ts - segments[-1][1] <= INTERVAL * 6:
            segments[-1][1] = ts + INTERVAL
        else:
            segments.append([ts, ts + INTERVAL, lid])
        last = lid
    share = {l["id"]: 100 * sum(r[1] == l["id"] for r in rows) / len(rows) if rows else None for l in LINKS}
    return {"share": share, "segments": segments, "switches": switches[::-1][:50]}


def report(hours):
    now = int(time.time())
    start = now - hours * 3600
    size = max(INTERVAL * 2, hours * 3600 // 240)
    con, links = db(), []
    for l in LINKS:
        rows = con.execute("SELECT ts,up,ms,loss,cause FROM medicao WHERE link=? AND ts>=? ORDER BY ts", (l["id"], start)).fetchall()
        speeds = con.execute("SELECT ts,down,up FROM speed WHERE link=? AND ts>=? ORDER BY ts", (l["id"], start)).fetchall()
        buckets, outages, cur, prev = {}, [], None, 0
        for ts, up, ms, loss, cause in rows:
            b = buckets.setdefault((ts - start) // size, [0, 0, 0.0, 0])
            b[0] += 1
            b[1] += 1 - up
            if ms is not None:
                b[2] += ms
                b[3] += 1
            if cur and (up or ts - prev > INTERVAL * 4):
                outages.append(cur)
                cur = None
            if not up:
                cur = cur or {"start": ts, "end": ts, "n": 0, "cause": cause}
                cur["end"], cur["n"] = ts + INTERVAL, cur["n"] + 1
            prev = ts
        if cur:
            outages.append(cur)
        n, lat = len(rows), [r[2] for r in rows if r[2] is not None]
        avg = lambda v: sum(v) / len(v) if v else None
        links.append({
            "id": l["id"], "name": l["name"], **state[l["id"]],
            "uptime": 100 * sum(r[1] for r in rows) / n if n else None,
            "coverage": min(100, 100 * n * INTERVAL / (hours * 3600)),
            "ms": avg(lat), "loss": avg([r[3] for r in rows]),
            "down": avg([s[1] for s in speeds if s[1] is not None]), "up": avg([s[2] for s in speeds if s[2] is not None]),
            "speeds": speeds, "outages": [o for o in outages if o["n"] >= OUTAGE_MIN][::-1][:50],
            "series": [[start + k * size + size // 2, b[2] / b[3] if b[3] else None, 100 * b[1] / b[0]] for k, b in sorted(buckets.items())],
        })
    con.close()
    fresh = now - route["seen"] < INTERVAL * 6
    return {"in_use": route["link"] if fresh else None, **usage(start), "now": now, "start": start, "bucket": size, "links": links}


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, kind="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        return self.headers.get("Host") in ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT)

    def do_GET(self):
        u = urlparse(self.path)
        if not self.local():
            return self.reply(403, b"{}")
        if u.path == "/":
            with open(os.path.join(HERE, "painel.html"), "rb") as f:
                return self.reply(200, f.read(), "text/html")
        if u.path == "/api":
            try:
                hours = min(24 * 90, max(1, int(parse_qs(u.query).get("h", ["24"])[0])))
            except ValueError:
                hours = 24
            return self.reply(200, json.dumps(report(hours)).encode())
        self.reply(404, b"{}")

    def do_POST(self):
        # O cabeçalho próprio impede que outro site dispare testes pelo navegador.
        if not self.local() or self.path != "/testar" or self.headers.get("X-Monitor") != "1":
            return self.reply(403, b"{}")
        for e in speed_now.values():
            e.set()
        self.reply(202, b"{}")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    db().close()
    if not os.environ.get("MONITOR_ONLY_WEB"):
        for l in LINKS:
            threading.Thread(target=keep_running, args=(l,), daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
