# Release image: NOT an application. It carries only the manifest and the deploy bundle that the VM reads.
# CI builds it from a directory `release/` holding release.json, docker-compose.prod.yml and scripts/deploy_remote.sh.
# The VM pulls it with read-only credentials and copies /bundle/ out; nothing in it runs.
FROM scratch
COPY release/ /bundle/
