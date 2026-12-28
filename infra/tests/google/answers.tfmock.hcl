# What Google would answer, where a made-up word would not do.

mock_data "google_project" {
  defaults = {
    number = "123456789012"
  }
}

mock_data "google_cloud_quotas_quota_info" {
  defaults = {
    metric_unit      = "MiBy"
    dimensions_infos = [{ dimensions = {}, applicable_locations = ["global"], details = [{ value = "47683" }] }]
  }
}

mock_resource "google_service_account" {
  defaults = {
    email  = "axd-somebody@ax-demand-1234.iam.gserviceaccount.com"
    member = "serviceAccount:axd-somebody@ax-demand-1234.iam.gserviceaccount.com"
    name   = "projects/ax-demand-1234/serviceAccounts/axd-somebody@ax-demand-1234.iam.gserviceaccount.com"
  }
}
