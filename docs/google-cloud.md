# The lake and the warehouse on Google Cloud

The landed nights are the one thing here that nobody can make again. In Cloud Storage they outlive the
computer, and several computers can land into the same lake. The warehouse is made in DuckDB, on the computer
that runs the night, or [in BigQuery](bigquery.md). The lake does not need BigQuery, but BigQuery needs the
lake.

## What there will be

| In your project | What it is for |
| --------------- | -------------- |
| bucket `PROJECT-lake` | the nights. It is private, and what somebody deletes can be restored for a week |
| account `axd-landing` | lands. It may add files to the bucket and read them, and can replace or delete none |
| datasets `axdemand`, `_ax`, `_carrier`, `_checks`, `_test` | the warehouse: what the models make, the landed rows, those that broke a rule, and what tests leave behind for a day |
| account `axd-warehouse` | builds. It may read the bucket, fill these datasets and run queries, and can add nothing to the lake |
| a daily limit | all queries of a day may read 50 GB together. Then BigQuery refuses |
| the right to act as those accounts | for the `operator` in `terraform.tfvars`. Nobody gets a key: whoever is signed in gets a token for an hour |
| a budget | an e-mail when a month has cost half of an amount and all of it, or is heading there. It stops nothing |

[`infra/`](../infra) holds all of it.

**What it costs.** Nothing, for the invented chains. The first night of the demo is 25 MB and a later one
0.4 MB, and each takes 23 writes and 4 lists. In this region
[5 GB, 5,000 writes or lists and 50,000 reads a month are free](https://cloud.google.com/storage/pricing).
What BigQuery reads for it in a month is [less than a tenth](bigquery.md#what-it-costs) of what is free there.
The project needs a billing account all the same.

## What has been tried

| What | Where |
| ---- | ----- |
| A landing that is killed after each of its calls, and another computer that lands before each of them | in every run of the tests, with a bucket in memory |
| Google's own library, with large files, names that are taken and many writers at once | in CI, against [a stand-in](https://github.com/fsouza/fake-gcs-server) |
| A computer that is lost, and another that goes on in its place | `make drill-cloud` in CI, against the same stand-in |
| The Terraform | `terraform test`, with a mock in place of Google |
| Cloud Storage itself | on 28 December 2026, from an empty project: `terraform apply` and then a plan with nothing left to change, the tests, the drill, and `make demo` with its lake there |
| BigQuery | what Terraform makes there, on 28 December 2026. A night [with a stand-in](bigquery.md#what-has-been-tried), and not yet with Google's own |

## Setting it up

It takes the [gcloud CLI](https://cloud.google.com/sdk/docs/install) and
[Terraform](https://developer.hashicorp.com/terraform/install) 1.9 or later. All commands run in the
folder of this repository and in one terminal, since the first ones set names that the later ones use. They
are written for bash and zsh. In another shell, type `bash` first.

### 1. A project of its own

Sign in, first yourself and then the programs on this computer, both times with the account that the
billing account belongs to. Both open the browser.

```bash
gcloud auth login
```

```bash
gcloud auth application-default login
```

A project's name is taken once in the whole world, so this one ends with a number:

```bash
PROJECT=ax-demand-$RANDOM; echo "$PROJECT"
```

```bash
gcloud projects create "$PROJECT"
```

Whoever has used gcloud before is signed in for the project of that time, and Terraform would ask for its
notes in the name of that one. In this terminal, and nowhere else, it is the new one:

```bash
export GOOGLE_CLOUD_QUOTA_PROJECT="$PROJECT"
```

This has to print one billing account, such as `012345-6789AB-CDEF01`. If there are several, put the one
that should pay into `BILLING` yourself.

```bash
BILLING=$(gcloud billing accounts list --filter=open=true --format="value(name.basename())"); echo "$BILLING"
```

This has to say `billingEnabled: true`. Without it the next step ends with *billing account ... is disabled
in state absent*.

```bash
gcloud billing projects link "$PROJECT" --billing-account="$BILLING"
```

```bash
gcloud services enable --project="$PROJECT" bigquery.googleapis.com billingbudgets.googleapis.com cloudquotas.googleapis.com cloudresourcemanager.googleapis.com iam.googleapis.com iamcredentials.googleapis.com serviceusage.googleapis.com storage.googleapis.com
```

### 2. A place for Terraform's notes

Terraform writes down what it has made, in a bucket that has to be there before it.

```bash
gcloud storage buckets create "gs://$PROJECT-tfstate" --project="$PROJECT" --location=us-central1 --uniform-bucket-level-access --public-access-prevention
```

```bash
gcloud storage buckets update "gs://$PROJECT-tfstate" --versioning
```

### 3. The lake and the warehouse

The budget is a whole amount in the currency of the billing account, which this prints:

```bash
gcloud billing accounts describe "$BILLING" --format="value(currencyCode)"
```

5 is for dollars. For hryvnias, make it 200. Git ignores this file, because it says who you are and which
account pays.

```bash
cat > infra/terraform.tfvars <<END
project_id      = "$PROJECT"
billing_account = "$BILLING"
budget_amount   = 5
operator        = "$(gcloud config get-value account 2> /dev/null)"
END
cat infra/terraform.tfvars
```

```bash
terraform -chdir=infra init -backend-config="bucket=$PROJECT-tfstate"
```

This shows what it is about to make, `Plan: 31 to add`, and waits for a `yes`:

```bash
terraform -chdir=infra apply
```

If *Google does not enforce the daily limit yet* stands at the end, it is a warning. It can take some minutes,
and then `terraform -chdir=infra plan` has nothing to say.

### 4. Does it keep its promises

The tests write a few small files, find that they can neither replace nor delete them, and load some into
BigQuery. Then BigQuery says of every table of a night whether it would make it, which is free. What they leave
behind goes by itself. All nineteen have to pass. A new right takes some minutes to be known everywhere. The
tests wait for it, and say *403: a right is new to Google* until it is.

```bash
make check-cloud
```

The drill, a few minutes: a landing is cut off on its way to the bucket, two computers land one
night at the same moment, and both are lost with their disks. A new one fetches every night, goes on, and
its stock has to be what there truly was. The first line ends with *in Cloud Storage*. If it names the
stand-in, `terraform output` had nothing to say.

```bash
make drill-cloud LAKE="$(terraform -chdir=infra output -raw lake)" ACCOUNT="$(terraform -chdir=infra output -raw landing_account)"
```

### 5. Every night from now on

```bash
cat >> .env <<END
AXD_LAKE=$(terraform -chdir=infra output -raw lake)/demo
AXD_LAKE_ACCOUNT=$(terraform -chdir=infra output -raw landing_account)
END
```

Where `make demo` has run before, this sends the nights that are in `data/lake`, and then lands the next. If
it is cut off, the same command goes on from there.

```bash
uv run axd night
```

Where it has not, `make demo` builds the chain now and lands its first week in the bucket. `axd status` shows
where the lake is. The containers of `make up` do not read these settings: nobody is signed in there, and
their lake stays on its volume.

### 6. The warehouse in BigQuery

This is for whoever wants it. Without these lines DuckDB goes on making the tables.

```bash
cat >> .env <<END
AXD_WAREHOUSE=bigquery
AXD_BIGQUERY_PROJECT=$(terraform -chdir=infra output -raw project)
AXD_BIGQUERY_LOCATION=$(terraform -chdir=infra output -raw location)
AXD_BIGQUERY_ACCOUNT=$(terraform -chdir=infra output -raw warehouse_account)
END
```

If the last night has been landed already, this builds it again, now there:

```bash
uv run axd night
```

And this makes the same tables in DuckDB, to see that every row is the same:

```bash
uv run axd compare
```

## Good to know

**Another computer** needs steps 1 and 5 without the project: the two sign-ins, and the lines in its `.env`.
Its first `axd night` fetches every night, and then it lands and builds like the first. It builds in DuckDB or
in datasets of its own, because [the tables in BigQuery belong to one data folder](bigquery.md#good-to-know).
The invented chain is not in the bucket. It plays the part of AX, and it is in `data/sim`.

**A project from before 0.2.0a3** has a lake and no warehouse. In a new terminal, `GOOGLE_CLOUD_QUOTA_PROJECT`
has to name it again, as in step 1. Two services are new, and then Terraform makes the rest, `Plan: 18 to add`:

```bash
gcloud services enable --project="$GOOGLE_CLOUD_QUOTA_PROJECT" bigquery.googleapis.com cloudquotas.googleapis.com
```

```bash
terraform -chdir=infra apply
```

**Another chain needs another path.** Nothing in the lake is ever deleted by `axd`, so `axd sim build` and
`make demo` refuse a path that has nights in it. Change the end of `AXD_LAKE` or take the line out.

**Two lakes.** *Has other nights than* means that this computer has landed nights the bucket does not know,
and the bucket has others. That is so when `AXD_LAKE` was pointed at the lake of another chain, or when
two computers landed for a while without the bucket. `axd` does not choose between them. If the bucket is
right, delete the nights that the message names from `data/lake` and run `axd night`.

**A night that has to go**, because it was landed while a computer's clock was ahead, is a folder in
`data/lake/ax` and `data/lake/carrier` of every computer that has fetched it, and the last file in `ax/log`
and `carrier/log` of the bucket. Delete the folders first, or one of them is sent again. The files take your
own rights, since the landing account cannot delete: `gcloud storage rm gs://BUCKET/PATH/ax/log/00007.json`.

**What was cut off** leaves files that no manifest names. Nobody reads them.

**Terraform in a new terminal** has to be told the project again, as in step 1:

```bash
export GOOGLE_CLOUD_QUOTA_PROJECT="$(sed -n 's/^project_id *= *"\(.*\)"/\1/p' infra/terraform.tfvars)"
```

## Taking it away

Take the lines out of `.env` first: the lake is in `data/lake` alone from then on, with every night this
computer has seen, and DuckDB makes the warehouse. The bucket does not go while there are nights in it, unless
it is told so. The tables in BigQuery do, since they can be made again. In a new terminal, Terraform needs the
line [above](#good-to-know) for that.

```bash
terraform -chdir=infra apply -var allow_destroy=true
```

```bash
terraform -chdir=infra destroy
```

That leaves the project with Terraform's notes in it, and with the daily limit, which Google does not take
back. Google keeps the project for 30 days and then forgets it:

```bash
gcloud projects delete "$(sed -n 's/^project_id *= *"\(.*\)"/\1/p' infra/terraform.tfvars)"
```
