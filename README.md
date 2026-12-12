# Hedra developer documentation
Fatao komi qui toujours fort dans le travail. Un jeune homme qui aime l'école qui travaille bien 
Source for [Hedra's documentation](https://www.hedra.com/docs), built with
Mintlify. The public docs cover the v3 developer platform.

## Local preview

Install the current Mintlify CLI (`npm install -g mint`), then run `mint dev`
from this directory. Configuration lives in `docs.json`. Run `mint broken-links`
before submitting navigation changes.

## Content and API schemas

- `index.mdx`: developer landing page.
- `pages/developer/v3/`: current guides.
- `openapi-v3.json`: generated v3 API contract and examples.

The `Sync OpenAPI schemas` workflow refreshes the v3 schema. Put documentation
annotations in `openapi-v3-overrides.json` so they
survive regeneration. The workflow injects SDK samples and runs
`scripts/generate_v3_reference_nav.py` to regenerate v3 reference navigation.
Keep operation descriptions in the backend route handlers or model catalog so
the published OpenAPI document and SDKs share the same technical documentation.
Do not set `x-mint.metadata.description` on an operation: Mintlify shows it
under the page title in place of the operation's description, and in the
meta description. Verify the API explanation in the page's main content and
Markdown export, excluding navigation cards and embedded OpenAPI schemas.
The workflow requires the `OPENAPI_SYNC_TOKEN` repository secret with contents
and pull-request write access.
To regenerate locally, run the v3 sync, sample injection, and navigation steps
from the workflow.

Hedra Support handles Studio help and provides the v2 migration guide on
request. Point retired Studio help URLs to Support. Keep retired model references
in the docs exclusion list so schema sync cannot restore their public pages.

## Publishing

The connected Mintlify deployment publishes changes to the default branch.
Review a preview and a pull request before merging. Local edits do not publish.

## Editing guidelines

Use current schemas and SDKs for examples. Distinguish generally available
features, research previews, and engineering-assisted deployments. Do not add
unreleased APIs, performance guarantees, or a legacy shutdown date without an
approved product source.

## Brand assets

Use the original SVGs from [Hedra's brand guide](https://brand.hedra.com/logo).
The sidebar uses the horizontal lockup at its original 567:56 aspect ratio:

- `assets/logo/light.svg`: [Carbon lockup](https://brand.hedra.com/assets/v1/logo-banner-carbon.svg).
- `assets/logo/dark.svg`: [White lockup](https://brand.hedra.com/assets/v1/logo-banner-white.svg).
- `assets/favicon.svg`: the unchanged path from the [White mark](https://brand.hedra.com/assets/v1/mark-white.svg), centered on a square Carbon background without stretching.

The light and dark page grounds use Stone (`#F2F1ED`) and Carbon (`#141414`)
from the [official tokens](https://brand.hedra.com/tokens.json). Source kit version:
1.5.0. Keep logo geometry and proportions intact when updating these files.
