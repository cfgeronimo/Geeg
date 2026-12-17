# llama.cpp json_schema_to_grammar.py (vendored, test-only)

- Source: https://github.com/ggml-org/llama.cpp, tag `b6984`, file `examples/json_schema_to_grammar.py`
  (the last tag before the file left `examples/`), unchanged.
- sha256 `1cd7970bacd2d06a6be0d8ac76719ac8532673231121b1961f87e9284bffb46e`.
- License: MIT (`LICENSE`, copied from the same tag).
- Used only by `test_worker_schemas.py` (design step 3: every worker schema passes llama.cpp's converter). Run with
  a local file path and no `--allow-fetch`: it never touches the network. Set `GEEG_LLAMA_SCHEMA_CONVERTER` to test
  another copy (for example the one shipped with the phone build).
