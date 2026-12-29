"""Robô que emite NFS-e no Emissor Nacional (nfse.gov.br) a partir de um CSV ou JSON.

  python robo_nfse.py notas.csv --validar          só confere o arquivo, sem abrir navegador
  python robo_nfse.py notas.csv --teste            preenche a primeira até a revisão e não emite
  python robo_nfse.py notas.csv                    pergunta antes de cada nota (s / n / todas / sair)
  python robo_nfse.py notas.csv --sem-perguntar    emite todas, sem perguntar

O login é feito por você, na janela que abre. O robô não resolve nem contorna captcha.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
import tomllib
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

BASE = "https://www.nfse.gov.br/EmissorNacional"
CAMPOS = {"id", "documento", "valor", "descricao", "competencia", "servico"}
OBRIGATORIOS = ("id", "documento", "valor", "descricao")
COLUNAS_RESULTADO = ["emitente", "id", "status", "documento", "valor", "competencia", "emitida_em", "chave", "assinatura"]
FIM_SEM_IBS_CBS = date(2027, 1, 1)
CHAVE = r"(?<![0-9A-Z])\d{7}[0-9A-Z]{43}(?![0-9A-Z])"


class Parar(Exception):
    """Algo não bateu: para tudo sem emitir."""


# ---------------------------------------------------------------- dados

def digitos(texto):
    return re.sub(r"\D", "", str(texto or ""))


def documento_valido(doc):
    if len(doc) not in (11, 14) or len(set(doc)) == 1:
        return False
    for fim in (len(doc) - 2, len(doc) - 1):
        if len(doc) == 11:
            pesos = range(fim + 1, 1, -1)
        else:
            pesos = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2] if fim == 12 else [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
        resto = sum(int(d) * p for d, p in zip(doc, pesos)) % 11
        if int(doc[fim]) != (0 if resto < 2 else 11 - resto):
            return False
    return True


def ler_valor(bruto):
    """Aceita 1234,56 / 1.234,56 / 1234.56 / 1234. Recusa 1.234, que pode ser mil ou um vírgula dois."""
    texto = str(bruto).strip().replace("R$", "").strip()
    if re.fullmatch(r"\d{1,3}(\.\d{3})+,\d{1,2}|\d+,\d{1,2}", texto):
        texto = texto.replace(".", "").replace(",", ".")
    elif not re.fullmatch(r"\d+(\.\d{1,2})?", texto):
        raise ValueError(f"valor '{bruto}' inválido ou ambíguo (use 1234,56)")
    try:
        valor = Decimal(texto)
    except InvalidOperation as erro:
        raise ValueError(f"valor '{bruto}' inválido") from erro
    if valor <= 0:
        raise ValueError("valor precisa ser maior que zero")
    return valor.quantize(Decimal("0.01"))


def reais(valor):
    return f"{valor:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def ler_data(bruto, hoje):
    texto = str(bruto or "").strip()
    if not texto:
        return hoje
    for formato in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(texto, formato).date()
        except ValueError:
            pass
    raise ValueError(f"competência '{bruto}' inválida (use DD/MM/AAAA ou AAAA-MM-DD)")


def limpar_descricao(texto):
    """O portal apaga travessão e aspas curvas; troca pelos equivalentes simples."""
    for de, para in {"–": "-", "—": "-", "“": '"', "”": '"', "‘": "'", "’": "'", "…": "..."}.items():
        texto = texto.replace(de, para)
    return re.sub(r"[^\S\n]+", " ", texto.replace("\r\n", "\n")).strip()


def ler_config(caminho):
    with open(caminho, "rb") as f:
        c = tomllib.load(f)
    try:
        c["emitente"]["cnpj"] = digitos(c["emitente"]["cnpj"])
        erros = []
        if len(c["emitente"]["cnpj"]) != 14 or not documento_valido(c["emitente"]["cnpj"]):
            erros.append("emitente.cnpj inválido")
        if not re.fullmatch(r"\d{7}", str(c["prestacao"]["municipio_ibge"])):
            erros.append("prestacao.municipio_ibge precisa ter 7 dígitos")
        if not re.fullmatch(r"\d{1,2},\d{2}", c["simples"]["aliquota"]):
            erros.append('simples.aliquota precisa ser texto, como "6,00"')
        if str(c["simples"]["regime_apuracao"]) not in ("1", "2", "3"):
            erros.append("simples.regime_apuracao precisa ser 1, 2 ou 3")
        c["prestacao"]["municipio_nome"]
        if c["servico_padrao"] not in c["servicos"]:
            erros.append("servico_padrao não existe em [servicos]")
        for nome, s in c["servicos"].items():
            if not re.fullmatch(r"\d{2}\.\d{2}\.\d{2}", s["codigo_nacional"]) or not re.fullmatch(r"\d{9}", s["nbs"]):
                erros.append(f"servicos.{nome}: codigo_nacional é 00.00.00 e nbs tem 9 dígitos")
    except KeyError as falta:
        raise Parar(f"falta {falta} no arquivo de configuração") from falta
    if erros:
        raise Parar("configuração: " + "; ".join(erros))
    return c


def ler_brutas(caminho):
    texto = Path(caminho).read_text(encoding="utf-8-sig")
    if Path(caminho).suffix.lower() == ".json":
        dados = json.loads(texto, parse_float=str, parse_int=str)
        if not isinstance(dados, list) or not all(isinstance(d, dict) for d in dados):
            raise Parar("o JSON precisa ser uma lista de notas")
        return dados
    cabecalho = texto.splitlines()[0] if texto.strip() else ""
    separador = ";" if cabecalho.count(";") >= cabecalho.count(",") else ","
    return list(csv.DictReader(texto.splitlines(keepends=True), delimiter=separador, strict=True))


def carregar_notas(caminho, config, hoje=None):
    """Lê e valida tudo antes de abrir o navegador. Um erro em qualquer linha recusa o arquivo inteiro."""
    hoje = hoje or date.today()
    notas, erros, vistos = [], [], set()
    for i, bruta in enumerate(ler_brutas(caminho), 1):
        onde = f"nota {i} (id {bruta.get('id') or '?'})"
        if None in bruta or None in bruta.values():
            erros.append(f"{onde}: número de colunas diferente do cabeçalho (descrição com o separador precisa de aspas)")
            continue
        falta = [c for c in OBRIGATORIOS if not str(bruta.get(c) or "").strip()]
        if falta:
            erros.append(f"{onde}: falta {', '.join(falta)}")
            continue
        try:
            nota = {
                "id": str(bruta["id"]).strip(),
                "documento": digitos(bruta["documento"]),
                "valor": ler_valor(bruta["valor"]),
                "descricao": limpar_descricao(str(bruta["descricao"])),
                "competencia": ler_data(bruta.get("competencia"), hoje),
                "servico": str(bruta.get("servico") or "").strip() or config["servico_padrao"],
            }
        except ValueError as erro:
            erros.append(f"{onde}: {erro}")
            continue
        if nota["id"] in vistos:
            erros.append(f"{onde}: id repetido")
        vistos.add(nota["id"])
        if not documento_valido(nota["documento"]):
            erros.append(f"{onde}: CPF/CNPJ inválido")
        if nota["servico"] not in config["servicos"]:
            erros.append(f"{onde}: serviço '{nota['servico']}' não existe na configuração")
        if len(nota["descricao"]) > 1000:
            erros.append(f"{onde}: descrição com mais de 1000 caracteres")
        if nota["competencia"] > hoje:
            erros.append(f"{onde}: competência no futuro")
        if nota["competencia"] >= FIM_SEM_IBS_CBS:
            erros.append(f"{onde}: competência a partir de 01/01/2027 exige IBS/CBS, que este robô ainda não preenche")
        # a competência só entra se foi informada: em branco ela muda a cada dia
        partes = [nota["documento"], str(nota["valor"]), nota["descricao"], nota["servico"], str(bruta.get("competencia") or "").strip()]
        nota["assinatura"] = hashlib.sha256("\x1f".join(partes).encode()).hexdigest()[:16]
        notas.append(nota)
    if erros:
        raise Parar("arquivo recusado, nada foi emitido:\n  - " + "\n  - ".join(erros))
    if not notas:
        raise Parar("o arquivo não tem notas")
    return notas


class Resultado:
    """O que já foi emitido. É o que impede nota em dobro: não apague este arquivo."""

    def __init__(self, caminho, emitente):
        self.caminho, self.emitente, self.linhas = Path(caminho), emitente, []
        if self.caminho.exists():
            with self.caminho.open(encoding="utf-8-sig", newline="") as f:
                self.linhas = list(csv.DictReader(f, delimiter=";"))

    def buscar(self, id_):
        return next((r for r in self.linhas if r["emitente"] == self.emitente and r["id"] == id_), None)

    def marcar(self, nota, status, chave=""):
        linha = self.buscar(nota["id"])
        if not linha:
            linha = dict.fromkeys(COLUNAS_RESULTADO, "")
            self.linhas.append(linha)
        linha.update(emitente=self.emitente, id=nota["id"], status=status, documento=nota["documento"], valor=reais(nota["valor"]),
                     competencia=nota["competencia"].strftime("%d/%m/%Y"), emitida_em=datetime.now().strftime("%d/%m/%Y %H:%M"),
                     chave=chave, assinatura=nota["assinatura"])
        temp = self.caminho.with_suffix(".tmp")
        with temp.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, COLUNAS_RESULTADO, delimiter=";", extrasaction="ignore")
            w.writeheader()
            w.writerows(self.linhas)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, self.caminho)

    def separar(self, notas):
        """Devolve (a emitir, avisos). Id já usado com outros dados para tudo."""
        fila, avisos = [], []
        for n in notas:
            r = self.buscar(n["id"])
            if not r:
                fila.append(n)
            elif r["assinatura"] != n["assinatura"]:
                raise Parar(f"o id {n['id']} já foi usado em outra nota ou os dados mudaram. Use um id novo.")
            elif r["status"] != "EMITIDA":
                avisos.append(f"PULADA {n['id']}: o robô caiu durante a emissão. Veja no portal: se a nota não saiu, apague a linha dela em {self.caminho.name}.")
        return fila, avisos


def conferir_revisao(texto, nota, config):
    """Compara a tela de revisão com o pedido. Devolve a lista do que não bateu."""
    corrido = re.sub(r"\s+", " ", texto)
    emitente, _, resto = corrido.partition("Tomador/Adquirente do Serviço")
    servico = config["servicos"][nota["servico"]]
    descricao = re.sub(r"\s+", " ", nota["descricao"])
    codigo = servico["codigo_nacional"] + (f".{servico['codigo_municipal']}" if servico.get("codigo_municipal") else "")
    esperado = {
        "emitente": config["emitente"]["cnpj"] in digitos(emitente),
        "tomador": nota["documento"] in digitos(resto[:400]),
        "competência": f"Data de Competência: {nota['competencia']:%d/%m/%Y}" in corrido,
        "código do serviço": f"Código completo do serviço: {codigo}" in corrido,
        "NBS": f"{servico['nbs']} -" in corrido,
        "descrição": f"Descrição do Serviço/Fornecimento: {descricao} Editar Serviço" in corrido,
        "valor": f"Valor da operação/serviço prestado: R$ {reais(nota['valor'])} " in corrido + " ",
        "valor líquido": f"Valor líquido da NFS-e: R$ {reais(nota['valor'])} " in corrido + " ",
    }
    return [nome for nome, ok in esperado.items() if not ok]


# ---------------------------------------------------------------- portal

class Portal:
    def __init__(self, config, porta=None):
        from selenium import webdriver
        self.config = config
        opcoes = webdriver.ChromeOptions()
        if porta:
            opcoes.debugger_address = f"127.0.0.1:{porta}"
        else:
            opcoes.add_argument("--start-maximized")
            opcoes.add_experimental_option("detach", True)
        self.nav = webdriver.Chrome(options=opcoes)

    def js(self, codigo, *args):
        return self.nav.execute_script(codigo, *args)

    def ate(self, condicao, oque, segundos=30):
        from selenium.common.exceptions import WebDriverException
        fim = time.time() + segundos
        while time.time() < fim:
            try:
                valor = self.js(f"return {condicao}")
                if valor:
                    return valor
            except WebDriverException:
                pass  # página trocando
            time.sleep(0.4)
        raise Parar(f"não apareceu: {oque}. Avisos da tela: {self.avisos()}")

    def avisos(self):
        return self.js("""return [...document.querySelectorAll(
            '.field-validation-error,.alert-danger,.alert-warning,.validation-summary-errors,.modal.in,.modal.show')]
            .filter(e=>e.getClientRects().length).map(e=>e.innerText.trim()).filter(Boolean).join(' | ').slice(0,500)""") or "nenhum"

    def etapa(self, nome):
        self.ate("document.readyState=='complete' && !!window.jQuery && "
                 f"location.pathname.toLowerCase().endsWith('/dps/{nome.lower()}')", f"etapa {nome}")
        time.sleep(0.8)

    def login(self):
        self.nav.get(f"{BASE}/Notas/Emitidas")
        print("Faça o login na janela que abriu. Espero até 10 minutos.", flush=True)
        self.ate("document.readyState=='complete' && location.hostname=='www.nfse.gov.br' && "
                 "/EmissorNacional/i.test(location.pathname) && !/login/i.test(location.pathname)", "login", 600)
        self.nav.get(f"{BASE}/Notas/Emitidas")
        self.ate("document.readyState=='complete'", "lista de notas")
        logado = self.js("return (document.body.textContent.match(/Logado como:\\s*([\\d.\\/-]+)/i)||[])[1]")
        if digitos(logado) != self.config["emitente"]["cnpj"]:
            raise Parar("o login não é do CNPJ que está na configuração")

    def radio(self, nome, valor):
        # o portal tem um campo escondido com o mesmo nome; type=radio é obrigatório
        alvo = f"document.querySelector('input[type=radio][name=\"{nome}\"][value=\"{valor}\"]:not(:disabled)')"
        self.ate(f"!!{alvo}", nome)
        self.js(f"{alvo}.click()")
        self.ate(f"{alvo}.checked", f"{nome} marcado")

    def lista(self, ident, valor):
        self.ate(f"[...document.querySelectorAll('#{ident} option')].some(o=>o.value=='{valor}')", f"opção {valor} em {ident}")
        self.js("jQuery('#'+arguments[0]).val(arguments[1]).trigger('chosen:updated').trigger('change')", ident, valor)

    def lista_remota(self, ident, valor, rotulo):
        """Listas que buscam no servidor: a opção só existe depois de escolhida."""
        self.js("""const s=jQuery('#'+arguments[0]);
            if(!s.find('option').filter((i,o)=>o.value==arguments[1]).length) s.append(new Option(arguments[2],arguments[1]));
            s.val(arguments[1]).trigger('change')""", ident, valor, rotulo)

    def digitar(self, ident, valor):
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys
        campo = self.nav.find_element(By.ID, ident)
        self.js("arguments[0].scrollIntoView({block:'center'})", campo)
        campo.send_keys(Keys.CONTROL, "a")
        campo.send_keys(valor, Keys.TAB)
        atual = campo.get_attribute("value")
        if re.sub(r"\W", "", atual) != re.sub(r"\W", "", valor):
            raise Parar(f"{ident} ficou com '{atual}', esperado '{valor}'")

    def avancar(self):
        self.js("[...document.querySelectorAll('button[type=submit]')].find(b=>/Avançar/i.test(b.innerText)).click()")

    def preencher(self, nota):
        c, servico = self.config, self.config["servicos"][nota["servico"]]
        self.nav.get(f"{BASE}/DPS/Pessoas/NovaNFSe")
        self.etapa("Pessoas")
        self.digitar("DataCompetencia", nota["competencia"].strftime("%d/%m/%Y"))
        time.sleep(1)
        self.radio("PreencherInfoIBSCBS", "0")
        self.radio("TipoEmitente", "1")
        self.ate(f"document.querySelector('#Prestador_Inscricao').value.replace(/\\D/g,'')=='{c['emitente']['cnpj']}'", "dados do emitente")
        self.lista("SimplesNacional_RegimeApuracaoTributosSN", str(c["simples"]["regime_apuracao"]))
        self.radio("Tomador.LocalDomicilio", "1")
        time.sleep(0.5)
        self.digitar("Tomador_Inscricao", nota["documento"])
        self.js("document.querySelector('#btn_Tomador_Inscricao_pesquisar').click()")
        nome = self.ate("document.querySelector('#Tomador_Nome').value.trim()", "nome do cliente")
        time.sleep(1)
        self.avancar()

        self.etapa("Servico")
        self.lista_remota("LocalPrestacao_CodigoMunicipioPrestacao", str(c["prestacao"]["municipio_ibge"]), c["prestacao"]["municipio_nome"])
        time.sleep(1.5)
        self.lista_remota("ServicoPrestado_CodigoTributacaoNacional", servico["codigo_nacional"], servico["codigo_nacional"])
        if servico.get("codigo_municipal"):
            self.lista("ServicoPrestado_CodigoComplementarMunicipal", servico["codigo_municipal"])
        self.radio("ServicoPrestado.HaExportacaoImunidadeNaoIncidencia", "0")
        time.sleep(1)
        self.lista("ServicoPrestado_CodigoNBS", servico["nbs"])
        self.digitar("ServicoPrestado_Descricao", nota["descricao"])
        self.avancar()

        self.etapa("Tributacao")
        self.digitar("Valores_ValorServico", reais(nota["valor"]))
        time.sleep(1.5)
        self.radio("ISSQN.HaRetencao", "0")
        self.radio("ValorTributos.TipoValorTributos", "4")
        time.sleep(0.8)
        self.digitar("ValorTributos_AliquotaSN", c["simples"]["aliquota"])
        self.avancar()

        self.etapa("EmitirNFSe")
        self.ate("!!document.querySelector('#btnProsseguir')", "botão Emitir")
        falhas = conferir_revisao(self.js("return document.body.innerText"), nota, c)
        if falhas:
            raise Parar("a revisão não bate com o arquivo em: " + ", ".join(falhas))
        return nome

    def emitir(self):
        self.js("document.querySelector('#btnProsseguir').click()")
        self.ate("/gerada com sucesso/i.test(document.body.innerText)", "confirmação da emissão", 90)

    def buscar_chave(self, nota, conhecidas):
        """Acha na lista de emitidas a chave da nota que acabou de sair. Vazio se não der certeza."""
        self.nav.get(f"{BASE}/Notas/Emitidas")
        self.ate("document.readyState=='complete' && !!document.querySelector('table tbody tr')", "lista de notas")
        linhas = self.js("return [...document.querySelectorAll('table tbody tr')].map(t=>[t.textContent, t.innerHTML])")
        achadas = []
        for texto, html in linhas:
            chave = re.search(CHAVE, html)
            if chave and chave.group(0) not in conhecidas and nota["documento"] in digitos(texto) \
                    and re.search(rf"(?<![\d.]){re.escape(reais(nota['valor']))}(?!\d)", texto):
                achadas.append(chave.group(0))
        return achadas[0] if achadas else ""


# ---------------------------------------------------------------- linha de comando

def rodar(a):
    config = ler_config(a.config)
    notas = carregar_notas(a.notas, config)
    resultado = Resultado(a.resultado or Path(a.config).with_name("resultado.csv"), config["emitente"]["cnpj"])
    fila, avisos = resultado.separar(notas)
    print(*avisos, sep="\n", end="\n" if avisos else "")
    print(f"{len(notas)} notas no arquivo, {len(fila)} para emitir, R$ {reais(sum((n['valor'] for n in fila), Decimal(0)))}.", flush=True)
    if a.validar or not fila:
        return

    portal = Portal(config, a.porta)
    portal.login()
    todas = a.sem_perguntar
    for i, n in enumerate(fila, 1):
        nome = portal.preencher(n)
        print(f"\n[{i}/{len(fila)}] id {n['id']} | {nome} | {n['documento']} | R$ {reais(n['valor'])} | "
              f"competência {n['competencia']:%d/%m/%Y} | {n['servico']}\n    {n['descricao']}", flush=True)
        if a.teste:
            print("Teste ok: parei na revisão, nada foi emitido.")
            return
        if not todas:
            r = ""
            while r not in ("s", "n", "todas", "sair"):
                r = input("    Emitir? (s / n / todas / sair): ").strip().lower()
            if r == "sair":
                return
            if r == "n":
                continue
            todas = r == "todas"
        # grava antes do clique: se cair no meio, a nota não é emitida duas vezes
        resultado.marcar(n, "VERIFICAR")
        portal.emitir()
        resultado.marcar(n, "EMITIDA")
        chave = portal.buscar_chave(n, {r["chave"] for r in resultado.linhas})
        resultado.marcar(n, "EMITIDA", chave)
        print("    EMITIDA", chave or "(chave não encontrada, veja no portal)", flush=True)


def main():
    for saida in (sys.stdout, sys.stderr):
        saida.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("notas", help="arquivo .csv ou .json")
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--resultado", help="padrão: resultado.csv ao lado da configuração")
    ap.add_argument("--porta", type=int, help="usa uma janela do robô já aberta (porta de depuração do Chrome)")
    modo = ap.add_mutually_exclusive_group()
    modo.add_argument("--validar", action="store_true")
    modo.add_argument("--teste", action="store_true")
    modo.add_argument("--sem-perguntar", action="store_true")
    try:
        rodar(ap.parse_args())
    except (Parar, OSError, UnicodeDecodeError, json.JSONDecodeError, tomllib.TOMLDecodeError, csv.Error) as e:
        sys.exit(f"\nPAREI: {e}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nInterrompido.")


if __name__ == "__main__":
    main()
