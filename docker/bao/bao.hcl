# Dev-only OpenBao config: single-node raft on a docker volume.
# Never reuse for shared/prod estates: no TLS, mlock off, single unseal
# share, loopback api_addr. Prod differs in seal, storage, and listener —
# never promote this file by copying it elsewhere.

storage "raft" {
  path = "/bao/data"
  node_id = "bao-dev-1"
}

listener "tcp" {
  address = "0.0.0.0:8200"
  tls_disable = true
}

api_addr = "http://127.0.0.1:8200"
cluster_addr = "https://127.0.0.1:8201"
ui = false
