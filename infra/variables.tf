variable "project_id" {
  description = "The Google Cloud project for all of this, made and linked to a billing account by hand."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.project_id))
    error_message = "A project id is 6 to 30 lowercase letters, digits and hyphens, and starts with a letter."
  }
}

variable "billing_account" {
  description = "The billing account that the project is linked to. The budget watches it."
  type        = string

  validation {
    condition     = can(regex("^[0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6}$", var.billing_account))
    error_message = "A billing account id looks like 012345-6789AB-CDEF01."
  }
}

variable "budget_amount" {
  description = "What a month may cost before e-mails say so, a whole amount in the currency of the billing account."
  type        = number

  validation {
    condition     = var.budget_amount >= 1 && floor(var.budget_amount) == var.budget_amount
    error_message = "The budget is a whole amount of at least 1."
  }
}

variable "operator" {
  description = "The Google account of whoever runs axd on their own computer, and so may act as the two service accounts."
  type        = string

  validation {
    condition     = can(regex("^[^@:[:space:]]+@[^@:[:space:]]+$", var.operator))
    error_message = "The operator is an e-mail address, without user: before it."
  }
}

variable "region" {
  description = "Where the lake and the tables are. Cloud Storage has its free tier in these three regions only."
  type        = string
  default     = "us-central1"

  validation {
    condition     = contains(["us-central1", "us-east1", "us-west1"], var.region)
    error_message = "The free tier of Cloud Storage is in us-central1, us-east1 and us-west1."
  }
}

variable "query_gb_a_day" {
  description = "What all queries of a day may read in BigQuery, in GB. The first 1,100 of a month are free."
  type        = number
  default     = 50

  validation {
    condition     = var.query_gb_a_day >= 1 && var.query_gb_a_day <= 1000
    error_message = "A day may read 1 to 1000 GB. A build of the demo reads 3."
  }
}

variable "allow_destroy" {
  description = "Whether terraform destroy may delete the lake with every night in it. Apply it as true first."
  type        = bool
  default     = false
}
