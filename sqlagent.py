import os
import struct
import time
import pyodbc
import asyncio
from dotenv import load_dotenv

from azure.identity import DefaultAzureCredential, AzureCliCredential
from agent_framework import Agent
from agent_framework.foundry import FoundryChatClient

load_dotenv()

# ==========================================
# 1. Database Tool Function (Azure SQL DB)
# ==========================================
def get_products() -> str:
    """
    Queries Azure SQL Database for active products using Azure Entra ID authentication.
    Returns details on ProductID, ProductName, Category, UnitPrice, UnitsInStock, and Discontinued status.
    """
    server = os.getenv("AZURE_SQL_SERVER")
    database = os.getenv("AZURE_SQL_DATABASE")

    if not server or not database:
        return "Error: AZURE_SQL_SERVER or AZURE_SQL_DATABASE environment variable is missing."

    try:
        # Acquire access token for Azure SQL via DefaultAzureCredential
        credential = DefaultAzureCredential()
        token_bytes = credential.get_token("https://database.windows.net/.default").token.encode("utf-16le")
        token_struct = struct.pack(f"<I{len(token_bytes)}s", len(token_bytes), token_bytes)

        # ODBC Driver 18 connection string
        conn_str = (
            "DRIVER={ODBC Driver 18 for SQL Server};"
            f"SERVER={server};"
            f"DATABASE={database};"
            "Encrypt=yes;"
            "TrustServerCertificate=no;"
        )

        SQL_COPT_SS_ACCESS_TOKEN = 1256  # Connection attribute for Azure AD Access Token

        # Connect using the Entra ID token, retrying to ride out serverless auto-resume
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                conn = pyodbc.connect(conn_str, attrs_before={SQL_COPT_SS_ACCESS_TOKEN: token_struct})
                break
            except pyodbc.Error:
                if attempt == max_attempts:
                    raise
                time.sleep(5 * attempt)
        cursor = conn.cursor()

        # Query your specific products table
        query = """
            SELECT ProductID, ProductName, Category, UnitPrice, UnitsInStock, Discontinued
            FROM products
            WHERE Discontinued = 0 OR Discontinued = 'false'
        """
        cursor.execute(query)
        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return "No active products found in the database."

        formatted_products = []
        for row in rows:
            p_id, name, category, price, stock, disc = row
            formatted_products.append(
                f"ID: {p_id} | Name: {name} | Category: {category} | "
                f"Price: ${float(price):.2f} | Stock: {stock} units"
            )

        return "\n".join(formatted_products)

    except Exception as e:
        return f"Azure SQL Database Error: {str(e)}"


# ==========================================
# 2. Main Execution
# ==========================================
async def main():
    project_endpoint = os.getenv("FOUNDRY_PROJECT_ENDPOINT")
    model_name = os.getenv("FOUNDRY_MODEL", "gpt-4o")

    # Initialize Foundry Client authenticated via Azure CLI
    client = FoundryChatClient(
        project_endpoint=project_endpoint,
        model=model_name,
        credential=AzureCliCredential()
    )

    # Initialize Microsoft Agent Framework Agent
    agent = Agent(
        client=client,
        name="AzureSQLProductsAgent",
        instructions=(
            "You are an e-commerce assistant with direct access to an Azure SQL Database. "
            "Help users check product pricing, inventory levels, categories, and availability. "
            "Always call the get_products tool when answering questions about products."
        ),
        tools=[get_products]  # Auto-registered Python function tool
    )

    print("Agent ready! Connected to Azure SQL Database via Microsoft Agent Framework.\nType 'exit' to quit.\n")

    # Interactive Loop
    while True:
        user_input = input("User: ")
        if user_input.lower() in ["exit", "quit"]:
            break

        response = await agent.run(user_input)
        print(f"\nAgent: {response}\n")

if __name__ == "__main__":
    asyncio.run(main())