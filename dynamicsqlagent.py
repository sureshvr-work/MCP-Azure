import os
import re
import struct
import time
import asyncio

import pyodbc
import sqlparse
from dotenv import load_dotenv

from azure.identity import DefaultAzureCredential, AzureCliCredential
from agent_framework import Agent
from agent_framework.foundry import FoundryChatClient

load_dotenv()

SQL_COPT_SS_ACCESS_TOKEN = 1256  # Connection attribute for Azure AD Access Token


def setup_tracing() -> None:
    """Send full request/response traces to Application Insights so they
    show up in the Foundry portal's Tracing tab, using the connection
    string directly (the project's Application Insights connection is
    configured with API-key auth, not Entra ID)."""
    conn_str = os.getenv("FOUNDRY_APPINSIGHTS_APIKEY")
    if not conn_str:
        return

    from azure.monitor.opentelemetry import configure_azure_monitor
    from agent_framework.observability import create_metric_views, create_resource, enable_instrumentation

    configure_azure_monitor(
        connection_string=conn_str,
        resource=create_resource(),
        views=create_metric_views(),
    )
    enable_instrumentation(enable_sensitive_data=True)

# Level 2 guardrails: app-side allowlist validation applied to every
# LLM-generated query before it ever reaches the database. This is a
# safety net, not the primary control - the DB login should also be
# granted SELECT-only permissions (level 1, done in Azure SQL, not here).
ALLOWED_TABLES = {"products"}
BLOCKED_KEYWORDS = (
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE",
    "EXEC", "EXECUTE", "MERGE", "GRANT", "REVOKE", "CREATE",
    "INTO", "SP_", "XP_",
)


class QueryValidationError(ValueError):
    pass


def validate_query(sql: str) -> str:
    """Raises QueryValidationError unless sql is a single, read-only
    SELECT statement against an allowed table. Returns the cleaned query."""
    if not sql or not sql.strip():
        raise QueryValidationError("Empty query.")

    cleaned = sql.strip().rstrip(";")

    if ";" in cleaned:
        raise QueryValidationError("Multiple statements are not allowed.")
    if "--" in cleaned or "/*" in cleaned:
        raise QueryValidationError("Comments are not allowed in the query.")

    parsed = [s for s in sqlparse.parse(cleaned) if s.token_first(skip_cm=True)]
    if len(parsed) != 1:
        raise QueryValidationError("Only a single SQL statement is allowed.")
    if parsed[0].get_type() != "SELECT":
        raise QueryValidationError(f"Only SELECT statements are allowed, got: {parsed[0].get_type()}")

    upper_sql = cleaned.upper()
    for keyword in BLOCKED_KEYWORDS:
        if re.search(rf"\b{keyword}\b", upper_sql):
            raise QueryValidationError(f"Query contains a disallowed keyword: {keyword}")

    referenced_tables = {
        t.lower() for t in re.findall(r"\b(?:FROM|JOIN)\s+\[?(\w+)\]?", cleaned, re.IGNORECASE)
    }
    if not referenced_tables:
        raise QueryValidationError("Could not determine the target table.")
    if not referenced_tables.issubset(ALLOWED_TABLES):
        disallowed = referenced_tables - ALLOWED_TABLES
        raise QueryValidationError(f"Query references disallowed table(s): {', '.join(disallowed)}")

    return cleaned


class DynamicSqlAgent:
    """Agent whose SQL tool executes LLM-generated queries instead of a
    fixed statement, validated by validate_query() before execution."""

    def __init__(self):
        self.server = os.getenv("AZURE_SQL_SERVER")
        self.database = os.getenv("AZURE_SQL_DATABASE")
        self.project_endpoint = os.getenv("FOUNDRY_PROJECT_ENDPOINT")
        self.model_name = os.getenv("FOUNDRY_MODEL", "gpt-4o")

    def _connect(self) -> pyodbc.Connection:
        credential = DefaultAzureCredential()
        token_bytes = credential.get_token("https://database.windows.net/.default").token.encode("utf-16le")
        token_struct = struct.pack(f"<I{len(token_bytes)}s", len(token_bytes), token_bytes)

        conn_str = (
            "DRIVER={ODBC Driver 18 for SQL Server};"
            f"SERVER={self.server};"
            f"DATABASE={self.database};"
            "Encrypt=yes;"
            "TrustServerCertificate=no;"
        )

        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                return pyodbc.connect(conn_str, attrs_before={SQL_COPT_SS_ACCESS_TOKEN: token_struct})
            except pyodbc.Error:
                if attempt == max_attempts:
                    raise
                time.sleep(5 * attempt)

    def run_query(self, sql: str) -> str:
        """
        Executes a read-only SQL SELECT query against the products table
        and returns the results. Only SELECT statements against the
        'products' table are permitted; anything else is rejected before
        it reaches the database.
        """
        if not self.server or not self.database:
            return "Error: AZURE_SQL_SERVER or AZURE_SQL_DATABASE environment variable is missing."

        try:
            safe_sql = validate_query(sql)
        except QueryValidationError as e:
            return f"Query rejected: {e}"

        try:
            conn = self._connect()
            cursor = conn.cursor()
            cursor.execute(safe_sql)
            columns = [col[0] for col in cursor.description] if cursor.description else []
            rows = cursor.fetchall()
            conn.close()

            if not rows:
                return "No rows returned."

            lines = []
            for row in rows:
                lines.append(" | ".join(f"{col}: {val}" for col, val in zip(columns, row)))
            return "\n".join(lines)

        except Exception as e:
            return f"Azure SQL Database Error: {str(e)}"

    def build_agent(self, client: FoundryChatClient) -> Agent:
        return Agent(
            client=client,
            name="DynamicSQLProductsAgent",
            instructions=(
                "You are an e-commerce assistant with access to an Azure SQL Database "
                "table named 'products' with columns: ProductID, ProductName, Category, "
                "UnitPrice, UnitsInStock, Discontinued. "
                "When the user asks about product pricing, inventory, categories, or "
                "availability, write a single T-SQL SELECT statement against the "
                "'products' table and call the run_query tool with it. "
                "Only ever write SELECT statements - never INSERT, UPDATE, DELETE, or "
                "any other statement type."
            ),
            tools=[self.run_query],
        )


async def main():
    setup_tracing()

    dynamic_agent = DynamicSqlAgent()

    client = FoundryChatClient(
        project_endpoint=dynamic_agent.project_endpoint,
        model=dynamic_agent.model_name,
        credential=AzureCliCredential(),
    )
    agent = dynamic_agent.build_agent(client)

    print("Dynamic query agent ready! Type 'exit' to quit.\n")

    while True:
        user_input = input("User: ")
        if user_input.lower() in ["exit", "quit"]:
            break

        response = await agent.run(user_input)
        print(f"\nAgent: {response}\n")


if __name__ == "__main__":
    asyncio.run(main())
