# Security

**These programs are for learning and for experiments.** Rattle is a research preview that has had no security audit, and neither has this repository. Please read [what is proved](docs/proofs.md) before you put one of the programs between an agent and something that matters.

## What to keep in mind

- The servers listen on 127.0.0.1 and ask for no password. Any program on the same machine can talk to them.
- The shell checker reads a command and gives its verdict. It does not run the command, and it is no sandbox.
- The file server keeps every path inside its folder with the kernel's help. Do not give it a folder that holds special files, such as `/proc`.
- The secret scanner knows fourteen rules, and finds nothing else.

## Reporting a problem

Please report a way around one of the programs in private, through **Security** and then **Report a vulnerability** on this repository's page. A command that the shell checker allows although it starts a program off the list, or a path that leaves the file server's folder, is just what we would like to hear about.

A problem in Rattle itself belongs to [its own repository](https://github.com/anthropics/rattle).
