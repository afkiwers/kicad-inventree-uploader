# Local InvenTree for development

A throwaway InvenTree (official `inventree/inventree:stable` image, Postgres) for developing and testing the
plugin. **Never point it at real data**: the admin login (`admin` / `inventree-dev-only`) is public.

```sh
docker compose -f dev/docker-compose.yml up -d     # start; web UI + API at http://localhost:8090
docker compose -f dev/docker-compose.yml ps        # wait until inventree-server is "healthy" (1-3 minutes)
python dev/seed.py                                 # categories, parts, assemblies; writes dev/.env.test
docker compose -f dev/docker-compose.yml down      # stop, keep the data
docker compose -f dev/docker-compose.yml down -v   # stop and DELETE the data (reset), then up + seed again
```

`seed.py` is idempotent (look-up by IPN before creating) and writes `dev/.env.test`
(`INVENTREE_TEST_URL`, `INVENTREE_TEST_TOKEN`; gitignored, the only place the token lives, never printed).
Tests marked `server` read that file and skip when it is missing or the server is unreachable.

There is no reverse proxy and no background worker: the API works without them; the web UI's static files and
background tasks (e.g. report generation) are not served.
