# Conformance tests

Behaviour tests that drive a real hub process from outside. They were written for the Python hub that this one replaced,
and passed unchanged against both; that is how the rewrite was checked, and they still guard the behaviour today.

`app/` keeps the module names the tests import, but has no behaviour of its own: every call goes to the hub process, over
HTTP where a person would use HTTP, and through the `testkit` endpoint for what a broker or a clock would do. That endpoint
exists only in a build with `--features testkit`; the shipped image is built without it.

From the repository root:

```sh
pip install -r hub/conformance/requirements.txt
(cd hub && cargo build --features homepulse-hub/testkit && cargo build -p homepulse-rules --example rules-table)
HOMEPULSE_HUB=$PWD/hub/target/debug/homepulse-hub PYTHONPATH=hub/conformance pytest -q hub/conformance/tests
```

The demo scenarios run ten times faster than on screen, so they can fail on a machine whose disk is busy. On Linux,
`TMPDIR=/dev/shm` keeps the test databases in memory and removes that dependency.
