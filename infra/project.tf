data "google_project" "this" {}

resource "google_project_service" "used" {
  # docs/google-cloud.md enables the same ones before the first plan. tests/test_docs.py compares them.
  for_each = toset([
    "bigquery.googleapis.com",
    "billingbudgets.googleapis.com",
    "cloudquotas.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "serviceusage.googleapis.com",
    "storage.googleapis.com",
  ])
  service = each.value

  # Something else in the project may use them too.
  disable_on_destroy = false
}

# It warns and stops nothing: Google has no switch that turns a project off at an amount.
resource "google_billing_budget" "month" {
  provider        = google.billing
  billing_account = var.billing_account
  display_name    = "ax-demand ${var.project_id}"

  budget_filter {
    projects        = ["projects/${data.google_project.this.number}"]
    calendar_period = "MONTH"
    # Before any credit, or a free trial would hide what this costs without one.
    credit_types_treatment = "EXCLUDE_ALL_CREDITS"
  }

  amount {
    specified_amount {
      units = tostring(var.budget_amount)
    }
  }

  threshold_rules {
    threshold_percent = 0.5
  }
  threshold_rules {
    threshold_percent = 1.0
  }
  threshold_rules {
    threshold_percent = 1.0
    spend_basis       = "FORECASTED_SPEND"
  }

  depends_on = [google_project_service.used]
}
