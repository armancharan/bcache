# Which Linux builds match the session measurements?

The [measured executable](../README.md) is a dynamically linked Linux
x86-64 binary. A clean [Ubuntu 24.04 rebuild](https://github.com/armancharan/bcache/actions/runs/53328133344)
matched it byte for byte. The default Docker trial built from the same
source passed the restart and SIGKILL checks but had a different digest.
Keep the performance numbers tied to the measured build.

## Rebuild in a temporary directory

The [reproduction script](../../../../../examples/linux/reproduce-rc2.sh)
[matched the executable](https://github.com/armancharan/bcache/actions/runs/53340095376)
both before and after packaging. The [recorded output](rebuild.txt)
includes the checks and recovery results. Follow the
[trial instructions](../../../../../examples/linux/README.md#reproduce-the-measured-x86-64-executable)
on an Ubuntu 24.04 x86-64 host.

The successful run used Blood 0.0.19, Ubuntu Clang 19.1.1 and LLD
18.1.3. The compiler wrapper selects LLD and maps the temporary source
path to the original path embedded in Lua file names. An [earlier
temporary build](https://github.com/armancharan/bcache/actions/runs/53335223916)
with path mapping alone produced a different digest and stopped before
the recovery trial. Toolchain packages can change. The digest check
determines whether a future rebuild matches.

## Check the executable

From this repository on Linux, point BIN at a trusted local copy.
The first command checks the digest without starting the program.

```sh
BIN=./bcache
echo "2db6b1701499c6898828939e8ae7ec5e11b73f8783ab965f6b3153cc02edb8dd  $BIN" | sha256sum -c -
readelf -W -d "$BIN" | grep NEEDED
readelf -W --dyn-syms "$BIN" | grep GLIBC_2.38
```

The hash identifies the executable alone. Runtime libraries, kernel,
CPU and workload also affect measurements.

## Check the runtime

This [loader check](https://github.com/armancharan/bcache/actions/runs/53337711206)
mounted the same file read-only in four x86-64 Linux images with
networking disabled. It invoked only `bcache --version`. A pass means
the binary loaded and printed its version. Server operation requires
separate testing.

| Container image | glibc | Result |
|---|---:|---|
| Ubuntu 22.04 | 2.35 | Loader failed |
| Ubuntu 24.04 | 2.39 | Printed version |
| Debian 12 bookworm slim | 2.36 | Loader failed |
| Debian 13 trixie slim | 2.41 | Printed version |

The [image IDs and errors](runtime) show that both older environments
lack GLIBC_2.38. The executable [depends on](needed) libc and libm and
[imports](required) four symbols at that version. This is a limitation
of this binary. A build targeting an older environment would need its
own qualification. With Docker, the container supplies these libraries.

For an isolated functional check, follow the [Docker trial](../../../../../examples/linux/README.md).
