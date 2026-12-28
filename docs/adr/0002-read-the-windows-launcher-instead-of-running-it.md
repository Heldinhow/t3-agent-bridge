# Read the Windows launcher instead of running it

On Windows, T3 Code installs its CLI as a batch file, `t3.cmd`. Running it means going through `cmd.exe`, which reinterprets symbols in arguments, so the bridge refused it and could not start threads, send messages or issue operation tokens on a default install. The bridge now reads the launcher, checks that it is exactly the text T3 Code writes, and starts the T3 executable it names directly with the same entry script and environment. Every other batch file is still refused.

## Considered Options

- **Run the launcher through `cmd.exe` with careful escaping**: the escaping rules are not reliable for arbitrary text.
- **Ship a native wrapper executable**: one more binary to build, install and trust.
- **Accept launchers that look similar**: survives small changes by T3 Code, but a modified file could make the bridge run something else.

## Consequences

- If T3 Code changes the text of its launcher, starting threads, sending messages and renewing operation tokens stop with a clear error until the bridge is updated. Notices and answers keep working while the current token is valid.
- The bridge does not check who owns the launcher. It is a T3 Code file, and whoever can change it can normally change the executable it names too.
- The launcher is read on every call, so moving or updating the T3 app needs no configuration change.
