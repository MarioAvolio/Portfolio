# Project: Agentic Microservices Portfolio (Primary Portfolio Project)

## Overview
A personal demo that runs on one machine with a fake model and invented data. A coordinator
delegates one question to specialist agents built with different frameworks, each in its own
service.

## Architecture
- Gateway: OIDC check, rate limit, fixed-path proxy
- agent-service: LangGraph coordinator, Microsoft Agent Framework writer, per-turn token budget
- researcher: OpenAI Agents SDK agent that searches team documents over MCP
- knowledge: LangChain retrieval over packaged Markdown
- reviewer: CrewAI task that checks the draft against its evidence
- platform-api, tool-server, worker: limits and ledger, MCP tools, event processing

## Key Design Decisions
- Specialists are called over A2A with a delegation token and the user token
- Every model call passes one gate that enforces the budget of the turn
- An answer without valid citations is not shown: the coordinator abstains

## Repository
github.com/MarioAvolio/Portfolio
