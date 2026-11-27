.PHONY: test demo check docker-config

test:
	PYTHONPATH=src python3 -m pytest -q

demo:
	PYTHONPATH=src python3 -m shelf_inspect demo

check:
	./scripts/check.sh

docker-config:
	docker compose --env-file .env.example -f docker/docker-compose.yml config --quiet
