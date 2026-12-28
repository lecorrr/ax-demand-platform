# The warehouse. Everything in it is made of the lake and can be made again, so terraform destroy
# deletes it without being told so first. BigQuery is paid by what the queries read, and three limits hold
# that down: of one query, of one build (both are AXD_BIGQUERY_MAX_GB) and, here, of a day.

locals {
  datasets = {
    axdemand         = "What the models make: the facts, and the features that are published."
    axdemand_ax      = "Every landed row of Dynamics AX."
    axdemand_carrier = "Every landed row of the carrier."
    axdemand_checks  = "The rows that broke a rule in the last build."
    axdemand_test    = "What the tests leave behind. It is gone after a day."
  }
  day_ms = 24 * 3600 * 1000
}

resource "google_bigquery_dataset" "warehouse" {
  # checkov:skip=CKV_GCP_81: Google's own encryption is enough for tables that anybody could make again
  for_each = local.datasets

  dataset_id                  = each.key
  description                 = each.value
  location                    = var.region # where the bucket is: files are loaded within one region
  delete_contents_on_destroy  = true
  default_table_expiration_ms = each.key == "axdemand_test" ? local.day_ms : null

  depends_on = [google_project_service.used]
}

resource "google_service_account" "warehouse" {
  account_id   = "axd-warehouse"
  display_name = "Builds the warehouse"
  description  = "Reads the lake and makes the tables in BigQuery. It cannot add a file to the lake."

  depends_on = [google_project_service.used]
}

resource "google_bigquery_dataset_iam_member" "warehouse" {
  for_each   = google_bigquery_dataset.warehouse
  dataset_id = each.value.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = google_service_account.warehouse.member
}

resource "google_project_iam_member" "warehouse_runs_queries" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.warehouse.member
}

# To load a file, BigQuery asks for the bucket as well as for the file.
resource "google_storage_bucket_iam_member" "warehouse" {
  for_each = toset(["roles/storage.legacyBucketReader", "roles/storage.objectViewer"])
  bucket   = google_storage_bucket.lake.name
  role     = each.value
  member   = google_service_account.warehouse.member
}

resource "google_service_account_iam_member" "operator_acts_as_warehouse" {
  service_account_id = google_service_account.warehouse.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "user:${var.operator}"
}

# What all queries of a day may read together. Google's own limit is 200 TiB, which would cost 1,250
# dollars. A day ends at midnight in California. Google does not delete such a wish: terraform destroy
# leaves it as it is.
resource "google_cloud_quotas_quota_preference" "queries_of_a_day" {
  provider = google.billing

  parent               = "projects/${var.project_id}"
  name                 = "bigquery-queries-of-a-day"
  service              = "bigquery.googleapis.com"
  quota_id             = "QueryUsagePerDay"
  justification        = "Nothing here reads more. A mistake should not either."
  ignore_safety_checks = "QUOTA_DECREASE_BELOW_USAGE,QUOTA_DECREASE_PERCENTAGE_TOO_HIGH"

  quota_config {
    preferred_value = floor(var.query_gb_a_day * pow(1000, 3) / pow(1024, 2)) # in MiB
  }

  depends_on = [google_project_service.used]
}

check "the_daily_limit_holds" {
  data "google_cloud_quotas_quota_info" "queries_of_a_day" {
    provider = google.billing

    parent   = "projects/${var.project_id}"
    service  = "bigquery.googleapis.com"
    quota_id = "QueryUsagePerDay"

    depends_on = [google_cloud_quotas_quota_preference.queries_of_a_day]
  }

  assert {
    condition = toset([
      for limit in data.google_cloud_quotas_quota_info.queries_of_a_day.dimensions_infos : limit.details[0].value
    ]) == toset([google_cloud_quotas_quota_preference.queries_of_a_day.quota_config[0].preferred_value])
    error_message = "Google does not enforce the daily limit yet. It takes some minutes: plan again."
  }

  assert {
    condition     = data.google_cloud_quotas_quota_info.queries_of_a_day.metric_unit == "MiBy"
    error_message = "Google counts the daily limit in ${data.google_cloud_quotas_quota_info.queries_of_a_day.metric_unit}, and this file in MiB."
  }
}
