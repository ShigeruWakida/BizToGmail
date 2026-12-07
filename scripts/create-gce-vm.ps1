# BizToGmail - create the always-on GCE e2-micro (free-tier eligible: us-west1, pd-standard <= 30 GB).
# NOT run automatically. Review, then run from PowerShell:  .\scripts\create-gce-vm.ps1
param(
    [string]$Project = "biztogmail",
    [string]$Zone = "us-west1-b",
    [string]$Name = "biztogmail-vm"
)
$ErrorActionPreference = "Stop"

gcloud services enable compute.googleapis.com --project $Project

# Ephemeral external IP (outbound only; no static IP). No inbound port is opened for the app: the web UI is
# reached over Tailscale. Admin SSH goes through IAP (rule below) or Tailscale SSH.
gcloud compute instances create $Name `
    --project $Project `
    --zone $Zone `
    --machine-type e2-micro `
    --image-family debian-12 `
    --image-project debian-cloud `
    --boot-disk-size 30GB `
    --boot-disk-type pd-standard `
    --network-interface network-tier=STANDARD `
    --tags biztogmail

# Optional hardening: drop the default public SSH/RDP/ICMP rules (they exist only if the default network does).
# Keep SSH via IAP instead:
gcloud compute firewall-rules create allow-ssh-from-iap `
    --project $Project `
    --network default `
    --direction INGRESS --action allow --rules tcp:22 `
    --source-ranges 35.235.240.0/20 `
    --target-tags biztogmail
Write-Host "Remove public SSH once Tailscale works:  gcloud compute firewall-rules delete default-allow-ssh --project $Project"

Write-Host ""
Write-Host "Next: gcloud compute ssh $Name --zone $Zone --project $Project --tunnel-through-iap"
Write-Host "      then run scripts/setup-gce.sh as root on the VM (see OPERATIONS.md cutover runbook)."
Write-Host ""
Write-Host "REMINDER: create a budget alert so a mistake cannot bill silently:"
Write-Host "  Console > Billing > Budgets & alerts > Create budget (e.g. 5 USD/month, alerts at 50/90/100%)."
Write-Host "  Free tier = 1 e2-micro in us-west1/us-central1/us-east1, 30 GB pd-standard, 1 GB/month egress (non-China/AU)."
Write-Host "  Standard-tier ephemeral IP and the stopped Cloud Run/Neon resources should be checked after cutover."
