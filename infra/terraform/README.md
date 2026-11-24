# Terraform (reference only)

Not applied, not tested, not maintained as working infrastructure. It documents what the
platform needs from a cloud so you can wire it into your organisation's own modules.

Per environment you need:

| Resource                           | AWS                        | Azure                                   | GCP                        |
| ---------------------------------- | -------------------------- | --------------------------------------- | -------------------------- |
| Kubernetes or container runtime    | EKS / ECS Fargate          | AKS                                     | GKE / Cloud Run            |
| PostgreSQL 16+ with `vector`       | RDS or Aurora PostgreSQL   | Database for PostgreSQL Flexible Server | Cloud SQL                  |
| Redis 7+                           | ElastiCache                | Azure Cache for Redis                   | Memorystore                |
| Secrets                            | Secrets Manager            | Key Vault                               | Secret Manager             |
| Image registry                     | ECR                        | ACR                                     | Artifact Registry          |
| Workload identity for model access | IRSA / task role (Bedrock) | Workload Identity (Azure OpenAI)        | Workload Identity (Vertex) |

Outputs to feed into the Helm chart: the secret holding `DATABASE_URL`, `REDIS_URL` and
`SECRET_KEY` (`existingSecret`), the registry prefix (`image.registry`), the hostname and
TLS secret (`ingress.*`), and the service account annotation (`serviceAccount.annotations`).

See `variables.tf` for the input surface of such a module.
