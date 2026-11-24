# Reference only: the inputs a deployment module for this platform needs.
# No resources are defined here on purpose; see README.md.

variable "environment" {
  description = "Environment name (staging, prod)."
  type        = string
}

variable "hostname" {
  description = "Public hostname of the web app, e.g. agentic.example.com."
  type        = string
}

variable "image_registry" {
  description = "Registry prefix for the api, worker and web images (with trailing slash)."
  type        = string
}

variable "image_tag" {
  description = "Release version or git SHA to deploy."
  type        = string
}

variable "postgres_instance_class" {
  description = "Size of the managed PostgreSQL instance (must support the vector extension)."
  type        = string
}

variable "redis_node_type" {
  description = "Size of the managed Redis node."
  type        = string
}

variable "oidc_issuer" {
  description = "Issuer URL of the identity provider."
  type        = string
}

variable "oidc_client_id" {
  description = "OAuth client id registered for the web app."
  type        = string
}

variable "llm_models" {
  description = "Logical model name to '<provider>:<model id>' (keys: default, fast, reasoning, embedding)."
  type        = map(string)
  default     = {}
}
