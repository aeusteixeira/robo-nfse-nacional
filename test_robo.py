import json
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

import robo_nfse as r

RAIZ = Path(__file__).parent
HOJE = date(2026, 12, 29)
REVISAO = """Informações Gerais
Data de Competência:
29/12/2026
CNPJ:
11.222.333/0001-81
Tomador/Adquirente do Serviço
CPF:
529.982.247-25
Código completo do serviço:
01.05.01.001
Item da NBS correspondente ao serviço/fornecimento prestado:
111032200 - Licenciamento
Descrição do Serviço/Fornecimento:
Mensalidade - dezembro
Editar Serviço
Valor da operação/serviço prestado:
R$ 1.299,00
Valor líquido da NFS-e:
R$ 1.299,00"""


class Testes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pasta = Path(self.tmp.name)
        self.config = r.ler_config(RAIZ / "config.exemplo.toml")

    def notas(self, *linhas):
        arq = self.pasta / "n.json"
        padrao = {"id": "1", "documento": "52998224725", "valor": "1299,00", "descricao": "Mensalidade – dezembro"}
        arq.write_text(json.dumps([padrao | l for l in linhas]), encoding="utf-8")
        return r.carregar_notas(arq, self.config, HOJE)

    def test_exemplos_csv_e_json_dao_o_mesmo(self):
        a, b = (r.carregar_notas(RAIZ / "exemplos" / f"notas.{e}", self.config, HOJE) for e in ("csv", "json"))
        for n in a + b:
            n.pop("assinatura")
        self.assertEqual(a, b)
        self.assertEqual(a[0]["competencia"], HOJE)

    def test_valor(self):
        for bruto, certo in {"299": "299", "299,9": "299.90", "1.234,56": "1234.56", "1234.56": "1234.56", "R$ 5,00": "5"}.items():
            self.assertEqual(r.ler_valor(bruto), Decimal(certo))
        for ruim in ("1.234", "0", "-5", "abc", "1,234.56", "12,345"):
            with self.assertRaises(ValueError, msg=ruim):
                r.ler_valor(ruim)
        self.assertEqual(r.reais(Decimal("1234567.5")), "1.234.567,50")

    def test_documento(self):
        self.assertTrue(r.documento_valido("11222333000181") and r.documento_valido("52998224725"))
        self.assertFalse(r.documento_valido("11222333000182") or r.documento_valido("11111111111") or r.documento_valido(""))

    def test_recusa_arquivo_com_erro(self):
        for ruim in ({"documento": "123"}, {"valor": "1.234"}, {"descricao": " "}, {"servico": "x"},
                     {"competencia": "30/12/2026"}, {"competencia": "31/02/2026"}):
            with self.assertRaises(r.Parar, msg=ruim):
                self.notas({}, {"id": "2"} | ruim)
        with self.assertRaises(r.Parar):
            self.notas({}, {})

    def test_recusa_2027_sem_ibs_cbs(self):
        arq = self.pasta / "n.json"
        arq.write_text(json.dumps([{"id": "1", "documento": "52998224725", "valor": 1, "descricao": "x"}]))
        with self.assertRaisesRegex(r.Parar, "IBS/CBS"):
            r.carregar_notas(arq, self.config, date(2027, 1, 1))

    def test_csv_com_separador_solto_na_descricao(self):
        arq = self.pasta / "n.csv"
        arq.write_text("id;documento;valor;descricao\n1;52998224725;10,00;a; b\n", encoding="utf-8")
        with self.assertRaisesRegex(r.Parar, "colunas"):
            r.carregar_notas(arq, self.config, HOJE)

    def test_nao_emite_duas_vezes(self):
        a, b, c = self.notas({}, {"id": "2"}, {"id": "3"})
        arq = self.pasta / "resultado.csv"
        res = r.Resultado(arq, "11222333000181")
        res.marcar(a, "EMITIDA", "X")
        res.marcar(b, "VERIFICAR")
        fila, avisos = r.Resultado(arq, "11222333000181").separar([a, b, c])
        self.assertEqual([n["id"] for n in fila], ["3"])
        self.assertEqual(len(avisos), 1)
        self.assertEqual(len(r.Resultado(arq, "outro").separar([a])[0]), 1)
        with self.assertRaises(r.Parar):
            r.Resultado(arq, "11222333000181").separar(self.notas({"valor": "5,00"}))

    def test_competencia_em_branco_nao_muda_a_assinatura(self):
        arq = self.pasta / "n.json"
        arq.write_text(json.dumps([{"id": "1", "documento": "52998224725", "valor": 1, "descricao": "x"}]))
        a, b = (r.carregar_notas(arq, self.config, d)[0]["assinatura"] for d in (HOJE, date(2026, 12, 30)))
        self.assertEqual(a, b)

    def test_revisao(self):
        nota = self.notas({})[0]
        self.assertEqual(r.conferir_revisao(REVISAO, nota, self.config), [])
        outra = self.notas({"documento": "11222333000181", "valor": "299,00", "descricao": "Mensalidade",
                            "competencia": "28/12/2026", "servico": "desenvolvimento"})[0]
        self.assertEqual(len(r.conferir_revisao(REVISAO, outra, self.config)), 7)


if __name__ == "__main__":
    unittest.main()
