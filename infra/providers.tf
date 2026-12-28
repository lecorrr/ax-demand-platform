provider "google" {
  project = var.project_id
  region  = var.region

  default_labels = {
    app        = "ax-demand"
    managed-by = "terraform"
  }
}

# The APIs for budgets and for quotas want to know which project a person's request counts against. Asking
# the other services the same way would need their APIs in place before the first of them is enabled.
provider "google" {
  alias                 = "billing"
  project               = var.project_id
  billing_project       = var.project_id
  user_project_override = true
}
