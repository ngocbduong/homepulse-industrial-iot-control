# Conformance tests

The tests in `backend/tests` were written for the Python hub. Here they run, **unchanged**, against the Rust hub.

`app/` has the same module names as the Python hub, but no behaviour of its own: every call goes to a real hub process,
over HTTP where a person would use HTTP, and through the `testkit` endpoint for what a broker or a clock would do. That
endpoint exists only in a build with `--features testkit`; the shipped image is built without it.

```sh
cargo build --features homepulse-hub/testkit
HOMEPULSE_HUB=target/debug/homepulse-hub PYTHONPATH=hub/conformance pytest backend/tests --ignore backend/tests/test_architecture.py
```

`test_architecture.py` is left out: it checks the import rules of the Python packages. In Rust the compiler keeps the
rules apart, because the crate `homepulse-rules` has no dependencies at all.
