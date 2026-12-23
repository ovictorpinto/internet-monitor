"""Testes sem rede: os comandos do macOS são trocados por respostas simuladas.

Rodar na raiz do repositório: /usr/bin/python3 -m unittest discover tests
"""
import json, os, sys, tempfile, threading, time, unittest

TMP = tempfile.TemporaryDirectory()
os.environ["MONITOR_DB"] = os.path.join(TMP.name, "teste.sqlite")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import monitor as m

CLARO, VIVO = m.LINKS
FAILED, NO_ROUTE = "o último teste falhou", "falta a rota no ER605"


def quality(down, up, endpoint):
    return json.dumps({"dl_throughput": down * 1e6, "ul_throughput": up * 1e6, "test_endpoint": endpoint})


class Base(unittest.TestCase):
    def setUp(self):
        original = m.run
        self.addCleanup(setattr, m, "run", original)
        m.run = self.fake_run
        m.route.update(link=None, candidate=None, seen=0)
        con = m.db()
        for table in ("medicao", "speed", "rota"):
            con.execute("DELETE FROM " + table)
        con.commit()
        con.close()
        self.offline = set()  # destinos que não respondem ao ping
        self.vpn = False      # a VPN leva o tráfego comum do Mac
        self.blocked = set()  # interfaces sem saída própria para a internet
        self.silent = False   # nenhum modem aparece no traceroute
        self.exits = {t: VIVO["modem"] for t in VIVO["targets"] + [m.FILE_IP, m.APPLE_VIVO]}
        self.default_exit = CLARO["modem"]
        self.curl = "104857600 11.0"
        self.pinned = quality(780, 90, "outro")
        self.unpinned = quality(700, 80, "outro")
        self.upload = quality(0, 150, m.APPLE_VIVO_NAME)

    def fake_run(self, cmd, timeout):
        tool, target = os.path.basename(cmd[0]), cmd[-1]
        if tool == "ifconfig":
            return "lo0 en0 en8\n"
        if tool == "ipconfig":
            return {"en0": "192.168.5.1", "en8": "192.168.0.1"}.get(cmd[2], "")
        if tool == "route":
            iface = cmd[cmd.index("-ifscope") + 1] if "-ifscope" in cmd else "utun9" if self.vpn else "en8"
            return "" if iface in self.blocked else "   route to: %s\n  interface: %s\n" % (target, iface)
        if tool == "ping":
            if target in self.offline:
                return "3 packets transmitted, 0 packets received, 100.0% packet loss\n"
            return "3 packets transmitted, 3 packets received, 0.0% packet loss\nround-trip min/avg/max/stddev = 20.5/20.6/20.8/0.1 ms\n"
        if tool == "traceroute":
            hop = "*" if self.silent else self.exits.get(target, self.default_exit) + "  2 ms"
            return " 1  192.168.0.1  1 ms\n 2  %s\n" % hop
        if tool == "curl":
            return self.curl
        if tool == "networkQuality":
            return self.upload if "-d" in cmd else self.pinned if "-r" in cmd else self.unpinned
        raise AssertionError("comando inesperado: %s" % cmd)


class Medicao(Base):
    def test_prefere_o_cabo_ao_wifi(self):
        self.assertEqual(m.find_iface(), ("en8", False))

    def test_no_ar(self):
        self.assertEqual(m.measure("en8", CLARO), (True, 20.6, 0.0, None))
        self.assertEqual(m.measure("en8", VIVO), (True, 20.6, 0.0, None))

    def test_modem_ligado_sem_internet(self):
        self.offline = set(VIVO["targets"])
        self.assertEqual(m.measure("en8", VIVO), (False, None, 100.0, "internet"))

    def test_modem_desligado(self):
        self.offline, self.silent = set(VIVO["targets"]), True
        self.assertEqual(m.measure("en8", VIVO), (False, None, 100.0, "modem"))

    def test_trafego_desviado_para_a_vivo(self):
        self.default_exit = VIVO["modem"]
        self.assertEqual(m.measure("en8", CLARO), (False, None, 100.0, "desviada"))

    def test_falha_local_nao_conta_como_queda(self):
        self.offline = set(CLARO["targets"]) | {m.ROUTER}
        self.assertEqual(m.measure("en8", CLARO), "falha local")

    def test_vpn_que_bloqueia_o_cabo_usa_o_wifi(self):
        self.vpn, self.blocked = True, {"en8"}
        self.assertEqual(m.find_iface(), ("en0", True))

    def test_vpn_que_bloqueia_tudo_pausa(self):
        self.vpn, self.blocked = True, {"en0", "en8"}
        self.assertEqual(m.find_iface(), (None, True))
        self.offline, self.silent = set(CLARO["targets"]), True
        self.assertEqual(m.measure("en8", CLARO), m.PAUSED)
        self.vpn = False  # desligou no meio da medição
        self.assertEqual(m.measure("en8", CLARO, True), m.PAUSED)

    def test_queda_com_vpn_e_modem_respondendo(self):
        self.vpn, self.offline = True, set(VIVO["targets"])
        self.assertEqual(m.measure("en0", VIVO, True), (False, None, 100.0, "internet"))

    def test_sem_vpn_a_falta_de_rota_e_ignorada(self):
        self.blocked = {"en0"}
        self.assertEqual(m.find_iface(), ("en8", False))

    def test_caminho_incerto(self):
        self.silent = True
        self.assertEqual(m.measure("en8", CLARO), "caminho incerto")


class Velocidade(Base):
    def test_claro(self):
        self.assertEqual(m.speed_test("en8", CLARO), (780.0, 90.0, None, None))

    def test_claro_descarta_o_servidor_da_vivo(self):
        self.pinned = quality(300, 9, m.APPLE_VIVO_NAME)
        self.assertEqual(m.speed_test("en8", CLARO), (700.0, 80.0, None, None))
        self.unpinned = self.pinned
        self.assertEqual(m.speed_test("en8", CLARO), (None, None, FAILED, FAILED))

    def test_vivo(self):
        down, up, note, note_up = m.speed_test("en8", VIVO)
        self.assertAlmostEqual(down, 305.04, places=2)
        self.assertEqual((up, note, note_up), (150.0, None, None))

    def test_vivo_sem_as_rotas(self):
        del self.exits[m.APPLE_VIVO]
        self.assertEqual(m.speed_test("en8", VIVO)[1:], (None, None, NO_ROUTE))
        del self.exits[m.FILE_IP]
        self.assertEqual(m.speed_test("en8", VIVO), (None, None, NO_ROUTE, NO_ROUTE))

    def test_download_e_upload_falham_separados(self):
        self.curl = "0 0.2"
        self.assertEqual(m.speed_test("en8", VIVO), (None, 150.0, FAILED, None))

    def test_botao_com_a_medicao_pausada_nao_repete_sem_intervalo(self):
        calls, stop, wake = [], threading.Event(), m.speed_now["claro"]

        def no_iface():
            if stop.is_set():
                raise SystemExit  # encerra só a thread do teste
            calls.append(1)
            return None, False

        thread = threading.Thread(target=m.worker, args=(CLARO,), daemon=True)

        def finish():
            stop.set()
            while thread.is_alive():
                wake.set()
                thread.join(0.05)
            wake.clear()

        self.addCleanup(m.state["claro"].update, dict(m.state["claro"]))
        self.addCleanup(setattr, m, "find_iface", m.find_iface)
        self.addCleanup(finish)  # roda primeiro, antes de restaurar find_iface
        m.find_iface = no_iface
        wake.set()
        thread.start()
        time.sleep(0.5)
        self.assertTrue(calls)
        self.assertLessEqual(len(calls), 2)


class Relatorio(Base):
    def test_troca_so_vale_apos_duas_leituras(self):
        m.note_route(CLARO["modem"])
        self.assertIsNone(m.route["link"])
        m.note_route(CLARO["modem"])
        m.note_route(VIVO["modem"])
        self.assertEqual(m.route["link"], "claro")
        m.note_route(VIVO["modem"])
        self.assertEqual(m.route["link"], "vivo")
        r = m.report(1)
        self.assertEqual([s[1] for s in r["switches"]], ["vivo"])
        self.assertEqual(r["share"], {"claro": 50.0, "vivo": 50.0})

    def test_uptime_quedas_e_medias(self):
        now, con = int(time.time()), m.db()
        for i, up in enumerate([1, 1, 0, 0, 1, 1, 0, 1]):  # a queda de uma só leitura não é listada
            con.execute("INSERT INTO medicao VALUES(?,?,?,?,?,?)",
                        (now - 300 + i * 30, "vivo", up, 20 if up else None, 0 if up else 100, None if up else "internet"))
        con.execute("INSERT INTO speed VALUES(?,?,?,?)", (now - 200, "vivo", 300, None))
        con.execute("INSERT INTO speed VALUES(?,?,?,?)", (now - 100, "vivo", None, 150))
        con.commit()
        con.close()
        vivo = m.report(1)["links"][1]
        self.assertEqual((vivo["uptime"], vivo["ms"], vivo["down"], vivo["up"]), (62.5, 20, 300, 150))
        self.assertEqual([(o["n"], o["cause"]) for o in vivo["outages"]], [(2, "internet")])


if __name__ == "__main__":
    unittest.main()
