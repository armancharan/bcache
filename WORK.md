# Open work

Pick something, [open an issue](https://github.com/armancharan/bcache/issues) saying you are on it, and follow [CONTRIBUTING.md](CONTRIBUTING.md). [LIMITS.md](LIMITS.md#known-weak-spots) describes how each of these behaves today.

| Work | Done when |
|---|---|
| Slow clients | Every client that stops reading has a time limit. Today only some do. |
| Waiting clients | Time in which the server itself is stopped does not count against clients that wait for a place. |
| Other systems | The server builds and passes its tests on Linux. |
