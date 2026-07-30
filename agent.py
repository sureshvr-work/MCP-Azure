"""
agent.py — Agent Framework agent (gpt-5 via Microsoft Foundry) wired to the
products-mcp SQL MCP Server (Data API builder on Azure Container Apps) built
in the earlier Foundry + Azure SQL demo.

Setup:
    pip install -r requirements.txt
    cp .env.example .env   # then fill in your real values
    az login               # FoundryChatClient authenticates via AzureCliCredential

Run:
    python agent.py
"""

import asyncio
import os

from dotenv import load_dotenv
from agent_framework import Agent, MCPStreamableHTTPTool
from agent_framework.foundry import FoundryChatClient
from azure.identity import AzureCliCredential

load_dotenv()

MCP_SERVER_URL = os.environ.get("PRODUCTS_MCP_URL", "https://<your-container-app-fqdn>/mcp")
FOUNDRY_PROJECT_ENDPOINT = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
FOUNDRY_MODEL = os.environ.get("FOUNDRY_MODEL", "gpt-5")

AGENT_INSTRUCTIONS = """
You are the Product Catalog Agent for a demo storefront.

You have access to a `products-mcp` tool backed by a live Azure SQL database
(the same Products table from the Data API builder MCP server). Use it to
answer any question about product name, category, price (UnitPrice), stock
level (UnitsInStock), or discontinued status.

Rules:
- Always call the MCP tool for data questions — never guess or invent product data.
- If the schema is unclear, call describe_entities before querying.
- If a user asks about something outside the product catalog, say so plainly.
- When quoting prices, use USD with two decimal places.
"""


async def main() -> None:
    # Points at the same /mcp endpoint from Step 3 of the SQL MCP demo —
    # no change needed on that side, this is just a different agent runtime
    # (Microsoft Agent Framework) consuming the same MCP server.
    products_mcp = MCPStreamableHTTPTool(
        name="products-mcp",
        url=MCP_SERVER_URL,
    )

    client = FoundryChatClient(
        project_endpoint=FOUNDRY_PROJECT_ENDPOINT,
        model=FOUNDRY_MODEL,
        credential=AzureCliCredential(),
    )
    agent = Agent(
        client=client,
        name="ProductCatalogAgent",
        instructions=AGENT_INSTRUCTIONS,
        tools=[products_mcp],
    )

    print(f"Product Catalog Agent ready ({FOUNDRY_MODEL} via Microsoft Foundry). Type a question, or 'exit' to quit.\n")

    while True:
        user_input = input("You: ").strip()
        if user_input.lower() in {"exit", "quit"}:
            break
        if not user_input:
            continue

        result = await agent.run(user_input)
        print(f"\nAgent: {result.text}\n")


if __name__ == "__main__":
    asyncio.run(main())
