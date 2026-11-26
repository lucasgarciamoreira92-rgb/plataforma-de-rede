#!/bin/sh

script_path=$0
case "$script_path" in
    /*) ;;
    *) script_path="$PWD/$script_path" ;;
esac

app_dir=$(CDPATH= cd -P "${script_path%/*}/" && pwd -P) || exit 1
if [ ! -f "$app_dir/server.py" ]; then
    printf '%s\n' 'Extraia o pacote inteiro e abra o lançador na mesma pasta que server.py.' >&2
    exit 1
fi

path_python=$(command -v python3 2>/dev/null || :)
for python in "$app_dir/.venv/bin/python" "$path_python" /opt/homebrew/bin/python3 /usr/local/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
    [ -n "$python" ] && [ -x "$python" ] || continue
    if [ "$python" = /usr/bin/python3 ] && ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
        continue
    fi
    if "$python" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
        exec "$python" -B "$app_dir/server.py" --open-browser "$@"
    fi
done

printf '%s\n' 'O mapa precisa do Python 3.10 ou mais recente. Instale-o e abra este lançador novamente.' >&2
exit 1
