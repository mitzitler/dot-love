## Backend - DotLove Serverless

The API, data and hosting for mitzimatthew.love, defined as a single AWS CDK (Python) stack.

```sh
backend/
|--app.py                        CDK app entry; reads context.config from cdk.json
|--cdk.json                      account, region, stack_env, SES and ACM cert config
|--infra/
  |--dot_love_core_stack.py      the whole stack: tables, Lambdas, API routes, buckets, CDN
  |--lambda/
  |  |--gizmo/                   users, RSVP, survey, Twilio texts, SES email (+ shared layer/)
  |  |--spectaculo/              registry items and claims
  |  |--daphne/                  game scoreboards
  |  |--miatun/                  thank-you letters, Handwrytten card mailing
  |  |--ses/                     SES bounce/complaint notifications -> S3
  |--jobs/                       one-off scripts (e.g. seed registry items from CSV)
```

![DotLove System Diagram](dot_love_sys_design.png "DotLove System Design")

### What gets deployed

- **API Gateway HTTP API** at `api.mitzimatthew.love` (stage `prod`, stage-wide throttling), with
  explicit routes to one Lambda per service (`/gizmo/*`, `/spectaculo/*`, `/daphne/*`, `/miatun/*`)
- **Lambdas** (Python 3.11) sharing one dependency layer (Powertools, Twilio, Stripe)
- **DynamoDB** tables, all on-demand and retained if the stack is deleted: users, survey_results,
  registry_items, registry_claims, scoreboard, letters, letters_disjoined_pairs
- **S3 + CloudFront**: the React build at `mitzimatthew.love`, plus media and game assets at
  `cdn.mitzimatthew.love`
- **SES** configuration set, with bounces and complaints stored in S3 for 30 days

DNS is managed outside AWS. After a deploy that changes a domain, set the CNAME records printed in
the stack outputs. Secrets live in SSM Parameter Store under `/dot-love/...` and are read at synth
time, so `cdk synth` needs AWS credentials (profile `personal`).

### Auth

There are no user accounts. Guest requests identify the guest with an `X-First-Last` header
(e.g. `jane_smith`). Admin routes require the `Internal-Api-Key` header, which each Lambda's
`@validate_internal_route` decorator checks.

### Setup

From the `backend` directory, create and enter a virtualenv:
```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
```

Build the shared Lambda layer (gitignored), using a Python 3.11 interpreter so compiled wheels match
the Lambda runtime:
```
pip install -r infra/lambda/gizmo/requirements.txt \
  --target infra/lambda/gizmo/layer/python/lib/python3.11/site-packages
```

### Deployment

```
cdk diff --profile personal     # check that no table or bucket is being replaced
cdk deploy --profile personal
```

The frontend isn't part of the stack deploy. Build it at the repo root with `npm run build`, upload
`build/` to the React bucket, then invalidate the React CloudFront distribution.

### Testing

Lambda functions include test suites in their respective `tests/` directories (e.g., `infra/lambda/daphne/tests/`).

**Running tests for a lambda function:**

Using pytest (recommended):
```bash
cd infra/lambda/<lambda-name>
python -m pytest tests/index_test.py -v
```

Using unittest:
```bash
cd infra/lambda/<lambda-name>
python -m unittest tests.index_test -v
```

**Test structure:**
- Helper function tests - Pure function unit tests
- API endpoint tests - Route handler and integration tests
- All external dependencies (boto3/DynamoDB, HTTP requests) are mocked
- Tests run completely offline without AWS credentials or external services
