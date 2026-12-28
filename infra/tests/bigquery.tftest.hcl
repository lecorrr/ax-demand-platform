# What has to stay true of the warehouse, checked without Google: the provider is a mock, so nothing is
# made where a run applies.

mock_provider "google" {
  source = "./tests/google"
}

mock_provider "google" {
  alias  = "billing"
  source = "./tests/google"
}

variables {
  project_id      = "ax-demand-1234"
  billing_account = "012345-6789AB-CDEF01"
  budget_amount   = 5
  operator        = "you@example.com"
}

run "a_day_of_queries_has_a_limit" {
  assert {
    condition     = google_cloud_quotas_quota_preference.queries_of_a_day.quota_config[0].preferred_value == "47683"
    error_message = "50 GB are 47,683 MiB, and Google counts in MiB."
  }
}

run "a_limit_that_google_does_not_enforce_is_noticed" {
  override_data {
    target = data.google_cloud_quotas_quota_info.queries_of_a_day
    values = {
      metric_unit      = "MiBy"
      dimensions_infos = [{ dimensions = {}, applicable_locations = ["global"], details = [{ value = "209715200" }] }]
    }
  }

  expect_failures = [check.the_daily_limit_holds]
}

run "a_limit_in_another_unit_is_noticed" {
  override_data {
    target = data.google_cloud_quotas_quota_info.queries_of_a_day
    values = {
      metric_unit      = "GiBy"
      dimensions_infos = [{ dimensions = {}, applicable_locations = ["global"], details = [{ value = "47683" }] }]
    }
  }

  expect_failures = [check.the_daily_limit_holds]
}

run "files_are_loaded_where_they_are" {
  assert {
    condition = alltrue([
      for dataset in google_bigquery_dataset.warehouse :
      dataset.location == lower(google_storage_bucket.lake.location)
    ])
    error_message = "BigQuery loads no file from another region."
  }
}

run "only_the_tables_of_tests_are_deleted_by_themselves" {
  assert {
    condition = alltrue([
      for name, dataset in google_bigquery_dataset.warehouse :
      dataset.default_table_expiration_ms == (name == "axdemand_test" ? 86400000 : null)
    ])
    error_message = "A table of the warehouse would be gone after a while, or one of a test would stay."
  }
}

run "who_builds_cannot_change_the_lake" {
  assert {
    condition = length(setsubtract(
      keys(google_storage_bucket_iam_member.warehouse),
      ["roles/storage.legacyBucketReader", "roles/storage.objectViewer"],
    )) == 0
    error_message = "The account of the warehouse can do more in the bucket than read."
  }

  assert {
    condition     = google_project_iam_member.warehouse_runs_queries.role == "roles/bigquery.jobUser"
    error_message = "The account of the warehouse can do more in the project than run queries."
  }

  assert {
    condition     = google_service_account_iam_member.operator_acts_as_warehouse.member == "user:you@example.com"
    error_message = "Somebody else than the operator can act as the account of the warehouse."
  }
}

run "wrong_values_are_refused" {
  command = plan

  variables {
    query_gb_a_day = 200000
  }

  expect_failures = [var.query_gb_a_day]
}
