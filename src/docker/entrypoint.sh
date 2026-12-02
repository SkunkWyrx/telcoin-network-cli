#!/bin/bash
set -e

# Default values
DATADIR=${DATADIR:-/app/data}
CHAIN=${CHAIN:-adiri}
PRIMARY_LISTENER_MULTIADDR=${PRIMARY_LISTENER_MULTIADDR:-/ip6/::/udp/49590/quic-v1}
WORKER_LISTENER_MULTIADDR=${WORKER_LISTENER_MULTIADDR:-/ip6/::/udp/49594/quic-v1}
EXTERNAL_PRIMARY_MULTIADDR=${EXTERNAL_PRIMARY_MULTIADDR:-$PRIMARY_LISTENER_MULTIADDR}
EXTERNAL_WORKER_MULTIADDR=${EXTERNAL_WORKER_MULTIADDR:-$WORKER_LISTENER_MULTIADDR}

# Binary path (moved to /app/bin after build cleanup)
BINARY="/app/bin/telcoin-network"

# Ensure data directory exists
mkdir -p "$DATADIR"

# Determine passphrase source (needed for both key generation and node startup)
# Debug: Show what we received (without exposing the actual passphrase)
if [ -n "${TN_BLS_PASSPHRASE+x}" ]; then
    if [ -n "${TN_BLS_PASSPHRASE}" ]; then
        PASSPHRASE_LENGTH=${#TN_BLS_PASSPHRASE}
        echo "DEBUG: TN_BLS_PASSPHRASE is set (length: ${PASSPHRASE_LENGTH} characters)"
        PASSPHRASE_SOURCE="env"
        echo "✓ Using BLS passphrase from environment variable (--bls-passphrase-source env)"
    else
        echo "DEBUG: TN_BLS_PASSPHRASE is set but empty"
        PASSPHRASE_SOURCE="ask"
        echo "⚠ Using interactive BLS passphrase (--bls-passphrase-source ask)"
        echo "  TN_BLS_PASSPHRASE is empty - set it in .env file to use non-interactive mode"
    fi
else
    echo "DEBUG: TN_BLS_PASSPHRASE is not set"
    PASSPHRASE_SOURCE="ask"
    echo "⚠ Using interactive BLS passphrase (--bls-passphrase-source ask)"
    echo "  Set TN_BLS_PASSPHRASE in .env file to use non-interactive mode"
fi

# Check if observer keys/config already exist
# Check for key files in the node-keys directory
# All three files must exist: bls.kw, primary.seed, and worker.seed
if [ ! -f "$DATADIR/node-keys/bls.kw" ] || [ ! -f "$DATADIR/node-keys/primary.seed" ] || [ ! -f "$DATADIR/node-keys/worker.seed" ]; then
    echo "Observer keys/config not found. Generating new keys..."
    
    if [ "$PASSPHRASE_SOURCE" = "env" ]; then
        echo "Using BLS passphrase from environment variable"
    else
        echo "Using interactive BLS passphrase (requires -it flag)"
    fi
    
    # Generate observer keys
    # For interactive mode, ensure we can read from terminal
    if [ "$PASSPHRASE_SOURCE" = "ask" ]; then
        # Check if we have a TTY available
        if [ -t 0 ]; then
            echo "Ready for passphrase input..." >&2
            "$BINARY" keytool generate observer \
                --datadir "$DATADIR" \
                --address 0x4444444444444444444444444444444444444444 \
                --bls-passphrase-source "$PASSPHRASE_SOURCE" \
                --external-primary-addr "$EXTERNAL_PRIMARY_MULTIADDR" \
                --external-worker-addrs "$EXTERNAL_WORKER_MULTIADDR"
        else
            echo "ERROR: No TTY available for interactive passphrase input." >&2
            echo "Please use one of the following:" >&2
            echo "  1. Set TN_BLS_PASSPHRASE environment variable" >&2
            echo "  2. Use 'docker compose run' instead of 'docker compose up'" >&2
            echo "  3. Use 'docker run -it' directly" >&2
            exit 1
        fi
    else
        "$BINARY" keytool generate observer \
            --datadir "$DATADIR" \
            --address 0x4444444444444444444444444444444444444444 \
            --bls-passphrase-source "$PASSPHRASE_SOURCE" \
            --external-primary-addr "$EXTERNAL_PRIMARY_MULTIADDR" \
            --external-worker-addrs "$EXTERNAL_WORKER_MULTIADDR"
    fi
    
    echo "Observer keys generated successfully"
else
    echo "Observer keys/config already exist. Skipping key generation."
fi

# Export network listener addresses for the node
export PRIMARY_LISTENER_MULTIADDR
export WORKER_LISTENER_MULTIADDR

# Start the observer node
echo "Starting Telcoin Network observer node..."
echo "Chain: $CHAIN"
echo "Data directory: $DATADIR"
echo "Primary listener: $PRIMARY_LISTENER_MULTIADDR"
echo "Worker listener: $WORKER_LISTENER_MULTIADDR"
echo "External primary addr: $EXTERNAL_PRIMARY_MULTIADDR"
echo "External worker addr: $EXTERNAL_WORKER_MULTIADDR"
echo "BLS passphrase source: $PASSPHRASE_SOURCE"
echo "HTTP RPC will be available on: http://0.0.0.0:8545"

HTTP_API=${HTTP_API:-eth,net,web3,rpc,debug,trace}
WS_ENABLED=${WS_ENABLED:-false}
WS_API=${WS_API:-$HTTP_API}
case "$WS_ENABLED" in
    true|false) ;;
    *) echo "WS_ENABLED must be true or false" >&2; exit 1 ;;
esac
WS_ARGS=()
if [ "$WS_ENABLED" = true ]; then
    WS_ARGS=(--ws --ws.addr 0.0.0.0 --ws.port 8546 --ws.api "$WS_API")
    echo "WebSocket RPC will be available on: ws://0.0.0.0:8546"
fi

NATIVE_ARGS=()
if [ "$CHAIN" = mainnet ] || [ "$CHAIN" = adiri ]; then
    NATIVE_ARGS=(--metrics 127.0.0.1:9101 --healthcheck 127.0.0.1:8080)
fi

exec "$BINARY" node -vvv \
    --http \
    --http.addr 0.0.0.0 \
    --http.port 8545 \
    --http.api "$HTTP_API" \
    "${WS_ARGS[@]}" \
    "${NATIVE_ARGS[@]}" \
    --chain "$CHAIN" \
    --bls-passphrase-source "$PASSPHRASE_SOURCE" \
    --datadir "$DATADIR"
