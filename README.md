# Robô NFS-e Nacional

Lê um arquivo com as notas e emite todas no [Emissor Nacional](https://www.nfse.gov.br/EmissorNacional), pelo navegador.
Qualquer sistema que gere um CSV ou JSON no formato abaixo consegue usar.

> **Nota emitida não dá pra editar, só cancelar ou substituir.** Confirme os códigos com o contador e confira a primeira nota.
> Projeto independente, sem vínculo com o governo.

## Instalar

Precisa de Python 3.11+ e Google Chrome.

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy config.exemplo.toml config.toml
```

Preencha o `config.toml` com o CNPJ, a alíquota do Simples e os códigos de serviço da empresa que emite.

## Formato das notas

| Campo | Obrigatório | Como preencher |
|---|---|---|
| `id` | sim | Código único da nota no seu sistema. É o que impede emitir em dobro. |
| `documento` | sim | CPF ou CNPJ do cliente, com ou sem pontuação |
| `valor` | sim | `1234,56`, `1.234,56` ou `1234.56` |
| `descricao` | sim | Texto que sai na nota, até 1000 caracteres |
| `competencia` | não | `DD/MM/AAAA` ou `AAAA-MM-DD`. Vazio = hoje |
| `servico` | não | Nome de um bloco `[servicos.*]` do `config.toml`. Vazio = `servico_padrao` |

Colunas a mais são ignoradas. Nome e endereço do cliente o portal busca pelo documento. Exemplos: [CSV](exemplos/notas.csv) e [JSON](exemplos/notas.json).

## Usar

```
.venv\Scripts\python robo_nfse.py notas.csv --validar         confere o arquivo, sem abrir o navegador
.venv\Scripts\python robo_nfse.py notas.csv --teste           preenche a primeira até a revisão, sem emitir
.venv\Scripts\python robo_nfse.py notas.csv                   pergunta antes de cada nota
.venv\Scripts\python robo_nfse.py notas.csv --sem-perguntar   emite todas
```

O robô abre o Chrome e espera **você fazer o login**. Ele não guarda senha e não contorna captcha.

## Proteções

- Um erro em qualquer linha recusa o arquivo inteiro, antes de abrir o navegador.
- Antes de emitir, compara a tela de revisão com o arquivo: emitente, cliente, data, código, NBS, descrição e valor.
- Grava cada nota no `resultado.csv`, com a chave de acesso. Rodar de novo pula as que já saíram. **Não apague esse arquivo.**
- Se cair no meio de uma emissão, marca `VERIFICAR` e não repete a nota até você conferir no portal.
- Não rode duas cópias ao mesmo tempo.

## O que ainda não faz

- **Competência a partir de 01/01/2027.** O portal passa a exigir IBS/CBS, e o robô recusa essas notas até isso ser implementado.
- Empresa fora do Simples Nacional, cliente no exterior, retenção de ISS, PIS/COFINS ou IRRF, obra, evento e dedução.
- Baixar PDF e XML: o portal pede captcha.

Só foi usado com emitente de São Paulo/SP. Em outra cidade, comece pelo `--teste`.

## Testes

```
.venv\Scripts\python -m unittest
```

## Licença

[MIT](LICENSE). Use por sua conta e risco: quem emite é responsável pelas próprias notas.
