# InvenTree API notes

Verified on 2026-12-13 against InvenTree 1.7.3 (API 570, Postgres, no background worker) from `dev/docker-compose.yml`.
Auth is `Authorization: Token <t>`.

## Server and auth
- `GET /api/` returns `server, version, apiVersion, instance, worker_running, ...`. A wrong token gives 401 here too;
  no token gives 200. `GET /api/user/me/` returns the username. 401 body `{"detail": "Invalid token."}`.
- `MIN_API_VERSION = 300` in `inventree_api.py` is a conservative guess (InvenTree 0.17), not measured.
  Only API 570 was tested.

## Parts (`/api/part/`)
- Without `limit` the answer is a plain list; with `limit` (and `offset`) it is `{count, next, previous, results}`.
- Filters that exist (from `/api/schema/`): `IPN`, `IPN_regex`, `active`, `assembly`, `component`, `search`,
  `ordering`, `exclude_id`, `has_ipn`, `revision_of`, `variant_of`, ... **Unknown filters are silently ignored**:
  `id__in`, `pk__in` and `pk` returned all parts, so there is NO multi-id filter. Unknown pks are fetched one by one
  with `GET /api/part/<pk>/` (404 `No Part matches the given query.` when missing).
- `IPN=` is an exact but **case-insensitive** match (`IPN=res-10k-0603` finds `RES-10K-0603`); a comma list does
  not work. `IPN_regex=^(A|B|C)$` is the batch lookup (also case-insensitive); the client escapes metacharacters
  itself. An invalid regex gives HTTP 500 (DataError), so the client falls back to one `IPN=` request per key.
- Inactive parts are returned by `IPN=` and by `search=` unless `active=true` is given.
- `search` matches IPN, name, description, ...: `search=PCBA&assembly=true&active=true` finds pk 22, 23, 24.
  Search is cheap (tens of ms).
- Revisions share the IPN (PCBA-DEMO rev A pk 22 and rev B pk 23): an IPN lookup is ambiguous when both are active.
- Fields used: `pk, name, IPN, revision, description, active, assembly, component, thumbnail (relative URL), full_name`.
  There is no BOM line count field on a part (so no `bom_line_counts`; `GET /api/bom/?part=X&limit=1` returns
  `count` if ever needed).
- Creating a scratch part takes ~4 s in this dev server; deleting needs `active=false` first (then DELETE gives 204).

## BOM (`/api/bom/`)
- `GET /api/bom/?part=<pk>` returns a plain list when `limit` is absent (paged dict with `limit`).
  `sub_part_detail=true` embeds the sub part.
- **It includes lines inherited from template parts** (`inherited: true`, `part` = the template's pk). Verified with a
  template and a variant: the variant's list has the template's line. The part's own lines are those with
  `part == <pk>`; the client flags the others `inherited_from_other`.
- Line fields: `pk, part, sub_part, quantity (float), raw_amount, reference, note, optional, consumable,
  allow_variants, inherited, validated, ...`.
- `POST /api/bom/` creates (201); `PATCH`/`DELETE /api/bom/<pk>/` (200/204). The schema lists a bulk DELETE on
  `/api/bom/`, not used.
- **Duplicate lines for the same sub part are accepted** (201), so the server can hold several: the diff handles it.
- Errors (400): quantity 0 -> `{"raw_amount": ["Quantity must be greater than zero"]}`; bad quantity on PATCH ->
  `{"quantity": ["Invalid value"]}`; reference > 5000 chars -> `{"reference": ["Ensure this field has no more than
  5000 characters."]}`; unknown sub part -> `{"sub_part": ["Invalid pk \"999\" - object does not exist."]}`.
- **Recursive BOM**: a part as its own sub part (and a template inside its variant) gives 400
  `{"sub_part": ["Invalid pk \"<pk>\" - object does not exist."]}` (the sub part list is filtered, the message is
  misleading). The client's diff catches the self case before sending.

## Validation
- `PUT /api/part/<pk>/bom-validate/` with `{"valid": true}` answered 200
  `{"task_id": "", "exists": false, "pending": false, "complete": true, "success": true}` immediately, although no
  worker runs in the dev compose (the work was done in-process). With a worker the answer may be pending; the
  report notes "validation is queued". `GET` on the same URL returns `bom_validated`, `bom_checked_by`,
  `bom_checked_date`. The part detail's own `bom_validated` stays null.
