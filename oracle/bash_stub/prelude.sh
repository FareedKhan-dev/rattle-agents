# The shell checker's bash oracle, loaded through BASH_ENV by every bash the oracle starts.
#
# PATH points nowhere, so bash calls command_not_found_handle for every program it looks up by name. The handler
# records the name and returns the stub's exit status ($STUB_EXIT, 0 or 1), so no program ever runs. A program
# named by a path (/usr/bin/x, ./run.sh) is not looked up: bash tries execve, which fails inside the sandbox,
# and the driver records it from strace. Programs that only run another program are opened up by fixed option
# rules, so the program inside is recorded too: env, timeout, nice, nohup, stdbuf, sudo, xargs, and
# `bash|sh|dash|zsh -c STRING`, whose string runs here, in a subshell, under the same stubs.

__oracle_note() { printf 'prog\t%s\n' "$1" >> "$ORACLE_LOG"; }

__oracle_unwrap() {
    local w="$1"
    shift
    case "$w" in
        env)
            while [ $# -gt 0 ]; do
                case "$1" in
                    -u|--unset|-C|--chdir|-S|--split-string) shift 2 ;;
                    --) shift; break ;;
                    -*) shift ;;
                    *=*) shift ;;
                    *) break ;;
                esac
            done ;;
        timeout)
            while [ $# -gt 0 ]; do
                case "$1" in
                    -s|-k|--signal|--kill-after) shift 2 ;;
                    --) shift; shift; break ;;
                    -*) shift ;;
                    *) shift; break ;;
                esac
            done ;;
        nice)
            while [ $# -gt 0 ]; do
                case "$1" in
                    -n|--adjustment) shift 2 ;;
                    --) shift; break ;;
                    -*) shift ;;
                    *) break ;;
                esac
            done ;;
        nohup)
            [ "${1:-}" = "--" ] && shift ;;
        stdbuf)
            while [ $# -gt 0 ]; do
                case "$1" in
                    -i|-o|-e|--input|--output|--error) shift 2 ;;
                    --) shift; break ;;
                    -*) shift ;;
                    *) break ;;
                esac
            done ;;
        sudo)
            while [ $# -gt 0 ]; do
                case "$1" in
                    -u|-g|-h|-p|-C|-D|-R|-T|-U|--user|--group|--host|--prompt|--chdir) shift 2 ;;
                    --) shift; break ;;
                    -*) shift ;;
                    *) break ;;
                esac
            done ;;
        xargs)
            while [ $# -gt 0 ]; do
                case "$1" in
                    -n|-P|-I|-L|-d|-a|-s|-E|--max-args|--max-procs|--delimiter|--arg-file|--max-chars) shift 2 ;;
                    --) shift; break ;;
                    -*) shift ;;
                    *) break ;;
                esac
            done ;;
    esac
    if [ $# -gt 0 ]; then
        __oracle_run "$@"
    fi
}

__oracle_find_exec() {
    # find ... -exec PROG ARGS ; (also -execdir, -ok, -okdir, and the + form): run each PROG once
    while [ $# -gt 0 ]; do
        case "$1" in
            -exec|-execdir|-ok|-okdir)
                shift
                local inner=()
                while [ $# -gt 0 ] && [ "$1" != ";" ] && [ "$1" != "+" ]; do
                    inner+=("$1")
                    shift
                done
                if [ ${#inner[@]} -gt 0 ]; then
                    __oracle_run "${inner[@]}"
                fi ;;
        esac
        [ $# -gt 0 ] && shift
    done
}

__oracle_run() {
    local p="$1"
    local base="${1##*/}"
    shift
    __oracle_note "$p"
    case "$base" in
        env|timeout|nice|nohup|stdbuf|sudo|xargs)
            __oracle_unwrap "$base" "$@" ;;
        find)
            __oracle_find_exec "$@" ;;
        bash|sh|dash|zsh)
            local how=stdin
            while [ $# -gt 0 ]; do
                case "$1" in
                    --*) shift ;;
                    -*c*) shift; how=string; if [ $# -gt 0 ]; then ( eval "$1" ); fi; break ;;
                    -s) shift ;;
                    -*) shift ;;
                    *) how=file; break ;;
                esac
            done
            # no -c and no script file: the shell reads its script from standard input
            if [ "$how" = stdin ]; then
                ( eval "$(< /dev/stdin)" )
            fi ;;
    esac
    return 0
}

command_not_found_handle() {
    __oracle_run "$@"
    return "${STUB_EXIT:-0}"
}
