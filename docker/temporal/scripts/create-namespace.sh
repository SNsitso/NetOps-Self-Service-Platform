#!/bin/sh
# One-shot job: wait for the Temporal server, then make sure the namespace exists.
# Idempotent: does nothing if the namespace is already registered.
set -eu

NAMESPACE="${DEFAULT_NAMESPACE:-default}"
RETENTION="${NAMESPACE_RETENTION:-7d}"
ADDRESS="${TEMPORAL_ADDRESS:?TEMPORAL_ADDRESS is required}"

attempt=1
until temporal operator cluster health --address "$ADDRESS" >/dev/null 2>&1; do
  if [ "$attempt" -ge 30 ]; then
    echo "Temporal server not healthy after $attempt attempts" >&2
    exit 1
  fi
  echo "Waiting for Temporal server ($attempt/30)..."
  attempt=$((attempt + 1))
  sleep 2
done

if temporal operator namespace describe --namespace "$NAMESPACE" --address "$ADDRESS" >/dev/null 2>&1; then
  echo "Namespace '$NAMESPACE' already exists"
else
  temporal operator namespace create --namespace "$NAMESPACE" --retention "$RETENTION" --address "$ADDRESS"
  echo "Namespace '$NAMESPACE' created (retention $RETENTION)"
fi
