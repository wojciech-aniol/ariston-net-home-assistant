# Ariston NET

Home Assistant custom integration, domain `ariston_net`. Fork of
fustom/ariston-remotethermo-home-assistant-v3. Code in `custom_components/ariston_net/`, tests in
`tests/`. It reaches the Ariston cloud only through the `ariston-net-api` library (module
`ariston_net_api`), our fork of fustom's `ariston` (repo `wojciech-aniol/python-ariston-net-api`,
version pinned in `manifest.json` and `requirements_test.txt`). Fix library bugs there with a
test; its merged PR releases it to PyPI and, within an hour, `bump-library.yml` bumps the pin
here. Never patch or vendor the library in this repo; fix it in its own repo. One approved
exception: `menu_items.py` replaces `async_get_menu_items` on the API object, to add menu item
IDs to the library's own request, and asks the blocked IDs 342-347 once at setup (see its
docstrings).

## Commands

- Set up once: `uv venv --python 3.14 .venv && uv pip install --python .venv/bin/python -r requirements_test.txt`
- Tests: `.venv/bin/python -m pytest -q`
- Coverage: `.venv/bin/python -m pytest -q --cov` (settings and the floor are in `pyproject.toml`)
- Lint and format: `.venv/bin/ruff check --fix . && .venv/bin/ruff format .`
- Accept snapshot changes: add `--snapshot-update`, only when the change is the goal.

Tests and lint pass before every commit.

## Map

- `__init__.py`: entry setup. Coordinators live in `entry.runtime_data` (`AristonData` in
  `coordinator.py`, typed as `AristonConfigEntry`); a disabled one is None.
- `coordinator.py`: polling, HTTP 429 backoff, auth errors start reauth. Up to four coordinators
  per entry: state, bus errors, energy and metering (heat produced from the web app, GALEVO
  heat pumps only); all but state are optional. Metering errors never start reauth.
- `errors.py`: sorts library errors (auth, 429, 5xx, other); `action_error` turns one into a
  translated `HomeAssistantError` and starts reauth on an auth error.
- `services.py`: `create_vacation` and `set_item_by_id`, registered once in `async_setup`.
- `entity.py`: base entity, base description, `is_entity_supported`, and `cloud_action`, the
  decorator every entity action needs (a test checks it). `const.py`: constants only.
- Each platform file holds its description class and list. Entity behaviour sits in description
  lambdas (`get_native_value`, `set_value`, ...). List order is entity order in snapshots.
- `tests/test_requests.py` counts cloud requests of setup, each poll and each action. A change
  that changes a count updates it there and says why in the PR.
- Library source: `.venv/lib/python3.14/site-packages/ariston_net_api/`. Devices: `galevo_device.py`,
  `bsb_device.py`, `velis_*`, `evo_*`, `lux*`, `lydos*`, `nuos_split_device.py`; HTTP and
  `ConnectionException` in `ariston_api.py`.

Save context: `sensor.py` has 600+ lines of descriptions, so grep it. Of `translations/` read only
`en.json`.

## Hard rules

- Never change the unique_id or entity_id of an existing entity. `description.name` is only the
  unique_id source: never edit it. Visible names come from `translation_key` in strings.json
  (`en.json` and `pl.json` too; icons in `icons.json`, where a sensor without one shows the icon
  of its device class). Most unique_ids are built from `description.name` (`entity.py`); zone
  numbers add the zone. Climate uses `{gateway}_{zone}` and the water heater
  `{gateway}-water_heater`. `tests/test_snapshots.py` guards this for a one-zone GALEVO device,
  BSB and the VELIS Evo family (device types come from the `device_type` fixture and
  `tests/fixtures/`): an unplanned snapshot change means the code change is wrong.
- Never shorten the default polling intervals or add cloud requests per poll. The cloud throttles
  accounts (HTTP 429 and 500). Approved exceptions: (owner's choice in plan 26) the metering
  coordinator sends 2 web requests (login and `GetData`) per energy interval, for heat pumps
  with metering while energy polling is on; (owner's choice in plan 28) VELIS
  devices read `plantSettings` again on every 10th state poll (`velis_update_state`);
  (owner's choice for issue #44) a Nuos Split reads menu item 358 on every state poll while
  its sensor, disabled by default, is enabled (`velis_update_state`).
- Keep config entry data and option keys. A change needs a config entry migration and a test.
- Keep the keys of `strings.json` and `translations/en.json` the same. `strings.json` may use
  `[%key:...%]` references, `en.json` holds the final English text.
- Ask the user before a refactor bigger than the plan says or a hand bump of `ariston-net-api`.
- Code, comments, commits and README are in English.

## Git

- `ariston-net` is the work branch, `main` holds released code. `origin` is the fork, `upstream` is
  fustom: never push there.
- Commit subject: imperative, no prefix, under 60 characters. The body says why.
- Releases are automatic (`.github/workflows/auto-release.yml`). Each PR merged into
  `ariston-net` that changes `custom_components/` bumps the `manifest.json` version, moves `main`
  and publishes a GitHub release, which HACS picks up. The bump is a patch; the PR label `minor`,
  `major` or `no-release` changes that. The label `patch`, `minor` or `major` also releases a PR
  that does not change `custom_components/`: HACS shows the README of the installed release, so
  a README fix needs one. Never bump the version, tag or release by hand. If a merge
  got no release by mistake, re-run its "Auto release" run (`gh run rerun <id>`).
- PR titles become the release notes, so write them for users. To ship several PRs as one
  release, label all but the last `no-release`.
- `bump-library.yml` runs every hour. When PyPI or the library's latest release tag has a newer
  `ariston-net-api` than the pin (PyPI's JSON can lag behind a release) and no open PR pins it
  yet, it waits up to 10 minutes until pip can download that version. Then it opens a PR that
  bumps `manifest.json` and `requirements_test.txt`, runs the tests, then merges it and starts
  "Auto release" (a patch). If the tests fail, the PR stays open for a fix; a newer version
  closes it. Closing a bot PR skips that version. Scheduled runs use the workflow from `main`.
