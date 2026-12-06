# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Secret Manager container definitions (zero hardcoded secret payloads).
# Populate secret versions out-of-band via `gcloud secrets versions add`.

resource "google_secret_manager_secret" "calendar_webhook_secret" {
  project   = var.project_id
  secret_id = "${var.project_name}-calendar-webhook-token"

  replication {
    auto {}
  }

  depends_on = [google_project_service.services]
}
