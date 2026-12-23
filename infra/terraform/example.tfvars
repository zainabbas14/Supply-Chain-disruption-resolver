# Copy to terraform.tfvars (gitignored) and fill in. Nothing here is a secret.
subscription_id = "00000000-0000-0000-0000-000000000000" # az account show --query id -o tsv
session         = "2026-12-27"
admin_ips       = ["203.0.113.7"] # curl -s https://api.ipify.org
alert_email     = ""              # optional: budget alerts
# location         = "centralindia"
# enable_aml_compute = true       # only when you are about to run an AML job
# enable_apim   = true            # M5/Window 2: APIM Consumption (first 1M calls/month free)
# enable_shadow = true            # + shadow app receiving a sample of served traffic
# enable_slm    = true            # M8/Window 2: SLM v3 on Container Apps (+ v2 in the shadow)
