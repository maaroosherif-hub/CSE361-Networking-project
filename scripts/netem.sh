#!/usr/bin/env bash
set -euo pipefail

IFACE="${IFACE:-lo}"

usage() {
    echo "usage: $0 apply|remove|status|command [baseline|symmetric_delay|high_jitter|bursty_loss]" >&2
    exit 2
}

netem_args() {
    case "$1" in
        baseline)        echo "" ;;
        symmetric_delay) echo "delay 50ms" ;;
        high_jitter)     echo "delay 40ms 20ms" ;;
        bursty_loss)     echo "loss 5% 10%" ;;
        *) echo "unknown scenario: $1" >&2; exit 2 ;;
    esac
}

[[ $# -ge 1 ]] || usage
action="$1"
scenario="${2:-}"

if [[ "$action" == "command" ]]; then
    [[ -n "$scenario" ]] || usage
    args="$(netem_args "$scenario")"
    if [[ -z "$args" ]]; then
        echo "none (tc qdisc del dev $IFACE root)"
    else
        echo "tc qdisc replace dev $IFACE root netem $args"
    fi
    exit 0
fi

if [[ "$(uname -s)" != "Linux" ]]; then
    echo "netem needs Linux (use WSL2 or a Linux VM)" >&2
    exit 3
fi
command -v tc >/dev/null 2>&1 || { echo "tc not found: sudo apt install iproute2" >&2; exit 3; }

SUDO=""
[[ "$(id -u)" -eq 0 ]] || SUDO="sudo"

case "$action" in
    apply)
        [[ -n "$scenario" ]] || usage
        args="$(netem_args "$scenario")"
        if [[ -z "$args" ]]; then
            $SUDO tc qdisc del dev "$IFACE" root 2>/dev/null || true
        else
            $SUDO tc qdisc replace dev "$IFACE" root netem $args
        fi
        tc qdisc show dev "$IFACE"
        ;;
    remove)
        $SUDO tc qdisc del dev "$IFACE" root 2>/dev/null || true
        tc qdisc show dev "$IFACE"
        ;;
    status)
        tc qdisc show dev "$IFACE"
        ;;
    *)
        usage
        ;;
esac
