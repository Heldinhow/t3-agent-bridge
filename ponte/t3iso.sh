#!/bin/sh
# T3 isolado, descartavel: t3iso.sh <pasta-base> <argumentos da CLI t3>
# Atalho para t3iso-win.py, que vale nos tres sistemas e desliga todo provedor real.
exec python3 "$(dirname "$0")/t3iso-win.py" "$@"
