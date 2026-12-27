# What has to stay true of the lake, checked without Google: the provider is a mock.

mock_provider "google" {
  mock_data "google_project" {
    defaults = {
      number = "123456789012"
    }
  }
}

mock_provider "google" {
  alias = "billing"
}

variables {
  project_id      = "ax-demand-1234"
  billing_account = "012345-6789AB-CDEF01"
  budget_amount   = 5
  operator        = "you@example.com"
}

run "a_landed_night_stays" {
  command = plan

  assert {
    condition     = google_storage_bucket.lake.force_destroy == false
    error_message = "terraform destroy would delete the nights without being told so first."
  }

  assert {
    condition     = google_storage_bucket.lake.soft_delete_policy[0].retention_duration_seconds >= 7 * 24 * 3600
    error_message = "docs/runbook.md promises a week to restore what somebody has deleted."
  }

  assert {
    condition = alltrue([
      for rule in google_storage_bucket.lake.lifecycle_rule :
      length(one(rule.condition).matches_prefix) > 0 && alltrue([
        for prefix in one(rule.condition).matches_prefix : contains(["test/", "drill/"], prefix)
      ])
    ])
    error_message = "A lifecycle rule matches more than what the tests and the drill leave behind."
  }

  assert {
    condition = length(setintersection(
      keys(google_storage_bucket_iam_member.landing),
      ["roles/storage.admin", "roles/storage.objectAdmin", "roles/storage.objectUser"],
    )) == 0
    error_message = "The landing account could delete a night, or replace one."
  }
}

run "nobody_outside_gets_in" {
  command = plan

  assert {
    condition = (
      google_storage_bucket.lake.public_access_prevention == "enforced"
      && google_storage_bucket.lake.uniform_bucket_level_access
    )
    error_message = "An object could be made public."
  }

  assert {
    condition     = google_service_account_iam_member.operator_acts_as_landing.member == "user:you@example.com"
    error_message = "Somebody else than the operator can act as the landing account."
  }
}

run "the_operator_need_not_own_the_project" {
  command = plan

  assert {
    condition = (
      google_project_iam_member.operator_asks_in_this_project.member == "user:you@example.com"
      && google_project_iam_member.operator_asks_in_this_project.role == "roles/serviceusage.serviceUsageConsumer"
    )
    error_message = "The operator could not ask for a token of the landing account."
  }
}

run "deleting_the_lake_takes_a_decision" {
  command = plan

  variables {
    allow_destroy = true
  }

  assert {
    condition     = google_storage_bucket.lake.force_destroy
    error_message = "allow_destroy does not reach the bucket."
  }
}

run "wrong_values_are_refused" {
  command = plan

  variables {
    project_id      = "Ax_Demand"
    billing_account = "my account"
    budget_amount   = 0.5
    operator        = "user:you@example.com"
    region          = "europe-west1"
  }

  expect_failures = [
    var.project_id,
    var.billing_account,
    var.budget_amount,
    var.operator,
    var.region,
  ]
}
