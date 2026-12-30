variable "project_id" {
  description = "GCP project for the app (the billed chatbot-demo project). Set via TF_VAR_project_id."
  type        = string
}

variable "region" {
  description = "Region for Cloud Run and the image registry (same region keeps image pulls free)."
  type        = string
  default     = "us-east4"
}

variable "ui_origin" {
  description = "Origin of the chat page (the shared stack's Pages project): the only browser origin allowed to call the API, and the only host whose Turnstile tokens count."
  type        = string
  default     = "https://spanish-support-chatbot.pages.dev"
}

variable "labels" {
  description = "Labels applied to every resource that supports them."
  type        = map(string)
  default     = { project = "showcase" }
}

variable "action_tools" {
  description = "Turns on block_card and open_ticket (ADR 0008). Only after MFA is on every account that can approve a deploy (#36), migration 0006 is applied, and audit_writer's password is in neon-api-urls."
  type        = bool
  default     = false
}
