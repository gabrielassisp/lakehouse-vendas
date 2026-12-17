# Databricks notebook source
# MAGIC %md
# MAGIC # Histórico da tabela Delta: correção, exclusão, atraso e replay
# MAGIC
# MAGIC Roda o pipeline **um lote por vez** e mostra como a Silver muda a cada execução:
# MAGIC
# MAGIC | execução | lote | o que chega |
# MAGIC |---|---|---|
# MAGIC | 1 | `001_initial` | três vendas novas (v1, v2, v3): R$ 350,00 |
# MAGIC | 2 | `002_changes` | correção do valor de v1, exclusão de v2, venda nova v4 |
# MAGIC | 3 | `003_late` | eventos antigos de v1 e v2 chegando atrasados |
# MAGIC | 4 | replay | os mesmos três lotes de novo |
# MAGIC
# MAGIC Depois mostra o `DESCRIBE HISTORY` da Silver e o time travel da venda v1 (antes e depois da correção).
# MAGIC
# MAGIC Funciona no **Databricks Free Edition**, em computação serverless. Rode as células em ordem.

# COMMAND ----------

# MAGIC %pip install "lakehouse-vendas @ git+https://github.com/gabrielassisp/lakehouse-vendas"
# MAGIC
# MAGIC # Se a instalação pelo GitHub falhar (rede bloqueada), comente a linha acima e use o
# MAGIC # wheel que o notebook 03_demo_serverless deixa no volume:
# MAGIC # %pip install /Volumes/workspace/default/vendas_input/packages/lakehouse_vendas-0.1.1-py3-none-any.whl

# COMMAND ----------

dbutils.library.restartPython()

# COMMAND ----------

# Configuração: catálogo padrão do Free Edition e um volume para os arquivos de entrada.
CATALOGO = "workspace"
PREFIXO = "vendas_historico"
VOLUME = f"/Volumes/{CATALOGO}/default/vendas_input"
ENTRADA = f"{VOLUME}/historico"
LOTES = ["001_initial", "002_changes", "003_late"]
RAW = "https://raw.githubusercontent.com/gabrielassisp/lakehouse-vendas/main/data/sample"

spark.sql(f"CREATE VOLUME IF NOT EXISTS {CATALOGO}.default.vendas_input")
for camada in ("bronze", "silver", "gold"):
    spark.sql(f"DROP SCHEMA IF EXISTS {CATALOGO}.{PREFIXO}_{camada} CASCADE")
dbutils.fs.rm(ENTRADA, True)
dbutils.fs.mkdirs(ENTRADA)

# COMMAND ----------

# Baixa os três lotes de exemplo do repositório.
# Plano B, se o download falhar: envie os três arquivos de data/sample/ para
# /Volumes/workspace/default/vendas_input/sample/ pela interface
# (Catalog > workspace > default > vendas_input > Upload) e rode esta célula de novo.
import urllib.request

conteudo = {}
for lote in LOTES:
    try:
        with urllib.request.urlopen(f"{RAW}/{lote}.jsonl", timeout=20) as resposta:
            conteudo[lote] = resposta.read().decode("utf-8")
    except Exception as erro:
        print(f"download de {lote} falhou ({erro}); lendo do volume")
        conteudo[lote] = dbutils.fs.head(f"{VOLUME}/sample/{lote}.jsonl", 1_000_000)
    print(lote, len(conteudo[lote].splitlines()), "eventos")

# COMMAND ----------

from vendas.databricks_job import run

SILVER = f"{CATALOGO}.{PREFIXO}_silver.sales"
GOLD = f"{CATALOGO}.{PREFIXO}_gold.daily_sales"


def executar(rotulo):
    metricas = run(spark, CATALOGO, PREFIXO, f"{ENTRADA}/*.jsonl")
    receita = spark.sql(f"SELECT COALESCE(SUM(revenue), 0) AS r FROM {GOLD}").first()["r"]
    print(f"{rotulo}: {metricas['active_sales']} vendas ativas, R$ {receita}")


# Execuções 1 a 3: um lote novo a cada vez (a Bronze acumula, a Silver recebe MERGE).
for numero, lote in enumerate(LOTES, start=1):
    dbutils.fs.put(f"{ENTRADA}/{lote}.jsonl", conteudo[lote], True)
    executar(f"execução {numero} ({lote})")

# Execução 4: replay dos mesmos arquivos. Nada deve mudar.
executar("execução 4 (replay)")

# COMMAND ----------

# MAGIC %md
# MAGIC ## Histórico da Silver
# MAGIC Uma linha por versão da tabela. Em `operationMetrics`, veja quantas linhas cada MERGE inseriu e atualizou.

# COMMAND ----------

historico = spark.sql(f"DESCRIBE HISTORY {SILVER}")
display(
    historico.selectExpr(
        "version",
        "timestamp",
        "operation",
        "operationMetrics['numTargetRowsInserted'] AS linhas_inseridas",
        "operationMetrics['numTargetRowsUpdated'] AS linhas_atualizadas",
        "operationMetrics['numOutputRows'] AS linhas_gravadas",
    ).orderBy("version")
)

# COMMAND ----------

# MAGIC %md
# MAGIC ## Time travel: as vendas v1 e v2 na primeira versão e na versão atual
# MAGIC v1 teve o valor corrigido de R$ 100,00 para R$ 120,00. v2 foi excluída e continua excluída,
# MAGIC mesmo depois do evento antigo que chegou atrasado e do replay.

# COMMAND ----------

display(spark.sql(f"""
    SELECT 'versão 0' AS momento, sale_id, op, source_version, amount_cents / 100 AS valor
    FROM {SILVER} VERSION AS OF 0
    WHERE sale_id IN ('v1', 'v2')
    UNION ALL
    SELECT 'atual', sale_id, op, source_version, amount_cents / 100
    FROM {SILVER}
    WHERE sale_id IN ('v1', 'v2')
    ORDER BY sale_id, momento DESC
"""))
