output "lake" {
  description = "The bucket of the lake, for AXD_LAKE with a path behind it."
  value       = google_storage_bucket.lake.url
}

output "landing_account" {
  description = "The account to land as, for AXD_LAKE_ACCOUNT."
  value       = google_service_account.landing.email
}
