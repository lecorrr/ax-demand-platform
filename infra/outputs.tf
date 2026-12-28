output "lake" {
  description = "The bucket of the lake, for AXD_LAKE with a path behind it."
  value       = google_storage_bucket.lake.url
}

output "landing_account" {
  description = "The account to land as, for AXD_LAKE_ACCOUNT."
  value       = google_service_account.landing.email
}

output "project" {
  description = "The project, for AXD_BIGQUERY_PROJECT."
  value       = var.project_id
}

output "warehouse_account" {
  description = "The account to build as, for AXD_BIGQUERY_ACCOUNT."
  value       = google_service_account.warehouse.email
}

output "location" {
  description = "Where the tables are, for AXD_BIGQUERY_LOCATION."
  value       = var.region
}
