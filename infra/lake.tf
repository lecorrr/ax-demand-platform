# The landed nights, which nobody can make again. The account that lands them may add files and read
# them. So nothing it does, by mistake or in somebody else's hands, costs a night that is there.

resource "google_storage_bucket" "lake" {
  # checkov:skip=CKV_GCP_62: what is changed about the bucket is in the Cloud Audit Logs already
  # checkov:skip=CKV_GCP_78: no object is ever replaced, and a deleted one can be restored for a week

  name                        = "${var.project_id}-lake"
  location                    = upper(var.region)
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.allow_destroy

  # `axd` looks every night whether all files are there, so a week is time to notice.
  soft_delete_policy {
    retention_duration_seconds = 7 * 24 * 3600
  }

  # What the tests and the drill leave behind. No rule may ever match a night that counts.
  lifecycle_rule {
    condition {
      age            = 1
      matches_prefix = ["test/", "drill/"]
    }
    action {
      type = "Delete"
    }
  }

  depends_on = [google_project_service.used]
}

resource "google_service_account" "landing" {
  account_id   = "axd-landing"
  display_name = "Lands the nights"
  description  = "Adds files to the lake and reads them. It can replace and delete none."

  depends_on = [google_project_service.used]
}

resource "google_storage_bucket_iam_member" "landing" {
  for_each = toset(["roles/storage.objectCreator", "roles/storage.objectViewer"])
  bucket   = google_storage_bucket.lake.name
  role     = each.value
  member   = google_service_account.landing.member
}

# No key is ever made. Whoever is signed in asks for a token that is good for an hour.
resource "google_service_account_iam_member" "operator_acts_as_landing" {
  service_account_id = google_service_account.landing.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "user:${var.operator}"
}

# Google counts the request for a token against this project. An owner may do that, nobody else.
resource "google_project_iam_member" "operator_asks_in_this_project" {
  project = var.project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "user:${var.operator}"
}
