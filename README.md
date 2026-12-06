# Bid Desk

An Azure-hosted agent that triages invitations to bid for a **fictional pavement-marking subcontractor** ("a field-services contractor scenario"). All company, customer and pricing data is **synthetic**. Public reference documents are cited with their sources.

Work in progress (2026-12-05). Done so far: `infra/guard/`, a $5 cost guard with a tested kill switch. See [docs/AZURE_CONCEPTS.md](docs/AZURE_CONCEPTS.md).

Teardown: `az group delete -n rg-biddesk && az group delete -n rg-biddesk-guard`
