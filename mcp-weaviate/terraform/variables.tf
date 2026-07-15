variable "prefix" { type = string }
variable "location" { type = string }
variable "tags" {
  type    = map(string)
  default = {}
}

variable "vnet_cidr" { type = string }
variable "subnet_aca_cidr" { type = string }
variable "subnet_weaviate_cidr" { type = string }
variable "subnet_pep_cidr" { type = string }
variable "weaviate_private_ip" { type = string }

variable "weaviate_vm_size" { type = string }
variable "weaviate_disk_gb" { type = number }
variable "weaviate_image" { type = string }

variable "mcp_min_replicas" { type = number }
variable "mcp_max_replicas" { type = number }
variable "mcp_image_tag" { type = string }

variable "apim_sku" { type = string }
variable "apim_publisher_name" { type = string }
variable "apim_publisher_email" { type = string }

variable "rate_limit_retrieve" { type = number }
variable "rate_limit_ingest" { type = number }
variable "rate_limit_public" { type = number }

variable "private_networking" {
  type    = bool
  default = false
}
# Logical group names that documents carry in securityGroups. One Entra security group
# is created per name, and GROUP_MAP maps its object ID back to the name.
variable "security_groups" {
  type    = list(string)
  default = ["Finance", "Legal"]
}
variable "enable_front_door" {
  type    = bool
  default = false
}
variable "enable_kv_private_endpoint" {
  type    = bool
  default = false
}
variable "log_retention_days" {
  type    = number
  default = 30
}

variable "budget_amount" { type = number }
variable "budget_start_date" { type = string }
variable "budget_contact_emails" { type = list(string) }
