# Sources, modifications, and license status

## Inherited Joint implementation

`agent/submission.py`, `repair/`, and most adjacent modules and assets originate from the user-supplied DASE7506-MP3-joint project. This project name identifies the source; it does not imply that all these files were originally authored by this repository's maintainer. The complete process used to create the original Joint training assets was not supplied.

Inherited files and historical hashes are listed under `base_sha256` in `provenance/inherited-source.json`. The original package did not include a confirmed umbrella open-source license. Preparing this release does not change ownership of those files.

## Selectoup rule search

`agent/peer_rules/` adapts [Selectoup/dase7506-mp3](https://github.com/Selectoup/dase7506-mp3), supplied during development as `dase7506-mp3-main.zip`. This is attributed code reuse, not an independently authored reimplementation.

Historical source archive SHA-256:

```text
8d10eaa9981fe9d36359deebfb4d2c465554113d5925c8587961cf795507a304
```

Per-file source and adaptation hashes are recorded in `provenance/inherited-source.json`. The main adaptations isolate modules, adjust relative imports, and integrate rule search into the tool-feedback loop. The other project's model weights, predicted answers, and grading references were not copied. The current configuration disables branches such as the prior that depend on that project's weights.

No LICENSE or COPYING file was found in the supplied archive. A GitHub metadata query on November 30, 2026 also returned `license: null` for the upstream repository. This records an unconfirmed license status, not permission for public redistribution. Attribution is retained, and the package has not been relabeled under MIT, Apache-2.0, or another umbrella license. Appropriate authorization from the relevant sources should be confirmed before redistribution.

## Development and release preparation

The added integration includes failure-feedback memory, late rule search, unified candidate arbitration, a residual ranker trained with hard negatives, and v25 runtime optimizations. An AI coding assistant was used during development and release preparation. An earlier, separate LoRA approach used DeepSeek-generated training material; its adapters, model, and training examples are not included in this runtime package.

`provenance/runtime-source.json` lists the 86 code and asset files retained from the frozen v25-fast implementation. Their bytes remain unchanged. Five unused experimental modules were excluded. The added `agent/entrypoint.py` and `agent/v25.json` explicitly select the fixed configuration. No additional task-specific training or test answers were embedded.

SQLGlot and psutil are installed through `requirements.txt` and are not vendored in this repository. Obtain the official course framework, databases, task bank, and grading references separately from the course page. This repository does not modify or redistribute them.
