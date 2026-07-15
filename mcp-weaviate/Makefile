SHELL := /bin/bash
.PHONY: help local-up local-down local-logs seed verify test init plan deploy destroy fmt

help:
	@echo "LOCAL (Claude Code may run these):"
	@echo "  make local-up     Build & run Weaviate + MCP locally, seed data"
	@echo "  make local-down   Stop local stack + delete volume"
	@echo "  make verify       Smoke test the local endpoints"
	@echo "  make test         Run pytest suite; target set by tests/config.yaml (local|prod)"
	@echo "AZURE (human runs these manually — DO NOT auto-run):"
	@echo "  make init | plan  Terraform init / plan"
	@echo "  make deploy       terraform apply  (ONE command to bring everything up)"
	@echo "  make destroy      terraform destroy (ONE command to tear everything down)"

# ---------- LOCAL ----------
local-up:
	cd local && docker compose up -d --build
	@echo "waiting for MCP to become healthy..."
	@for i in $$(seq 1 30); do curl -sf http://localhost:8090/health >/dev/null && break; sleep 2; done
	$(MAKE) seed
	@echo "Local stack is up on http://localhost:8090"

local-down:
	cd local && docker compose down -v

local-logs:
	cd local && docker compose logs -f

seed:
	cd local && docker compose exec -T mcp python seed.py

verify:
	@echo "health:" && curl -sf http://localhost:8090/health && echo
	@echo "public (should return the public doc):" && \
	  curl -sf -XPOST http://localhost:8090/public -H 'content-type: application/json' \
	  -d '{"vector":[0.1,0.1,0.1,0.1,0.1,0.1,0.1,0.1],"k":3}' && echo
	@echo "retrieve as Finance (should return the finance doc):" && \
	  curl -sf -XPOST http://localhost:8090/retrieve -H 'content-type: application/json' \
	  -H 'X-Auth-Groups: Finance' \
	  -d '{"vector":[0.2,0.2,0.2,0.2,0.2,0.2,0.2,0.2],"k":3}' && echo
	@echo "retrieve with no groups (should return empty — fail closed):" && \
	  curl -sf -XPOST http://localhost:8090/retrieve -H 'content-type: application/json' \
	  -d '{"vector":[0.2,0.2,0.2,0.2,0.2,0.2,0.2,0.2],"k":3}' && echo

test:
	pip install -q -r tests/requirements.txt
	pytest tests -q

# ---------- AZURE (manual) ----------
init:
	cd terraform && terraform init
plan:
	cd terraform && terraform init && terraform plan
deploy:
	cd terraform && terraform init && terraform apply -auto-approve
destroy:
	cd terraform && terraform destroy -auto-approve
fmt:
	cd terraform && terraform fmt -recursive
