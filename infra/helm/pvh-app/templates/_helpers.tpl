{{/*
Chart name, used as a prefix for resources that don't already have a
PVH-specific name of their own (the inherited NetworkPolicy files keep
their original pvh-* names verbatim instead of using this helper, to
stay a faithful, diffable lift of infra/k8s/network-policies/*.yaml).
*/}}
{{- define "pvh-app.name" -}}
{{- .Chart.Name -}}
{{- end -}}

{{- define "pvh-app.fullname" -}}
{{- .Release.Name -}}
{{- end -}}

{{/*
Common labels. app.kubernetes.io/name is the one the inherited
NetworkPolicies' podSelectors actually key on (api-gateway,
celery-worker, celery-beat, kafka-consumer) — see
infra/k8s/network-policies/20-api-gateway.yaml and
21-ingestion-workers.yaml. Getting this wrong silently breaks those
policies' pod selection without any error from Helm or Kubernetes.
*/}}
{{- define "pvh-app.labels" -}}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
app.kubernetes.io/part-of: patientvectorhub
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "pvh-app.selectorLabels" -}}
app.kubernetes.io/name: {{ .component }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
{{- end -}}

{{- define "pvh-app.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default "pvh-app" .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{/*
api-gateway and the ingestion image's three workloads all read the
same shared, non-secret env (.Values.env) plus the same Secret
(.Values.secrets) — see values.yaml's own comments on why secrets stay
empty there and are supplied at install time. Centralized here so all
four Deployments and the two setup Jobs stay in lockstep rather than
drifting as separate copy-pasted envFrom blocks.
*/}}
{{- define "pvh-app.envFrom" -}}
envFrom:
  - configMapRef:
      name: {{ include "pvh-app.fullname" . }}-config
  - secretRef:
      name: {{ include "pvh-app.fullname" . }}-secrets
  {{- if .Values.vault.enabled }}
  # Stage 12.4: periodic app token minted by the vault-bootstrap Job.
  # LAST so its VAULT_TOKEN overrides the empty one in the Secret above;
  # optional so pods still start when the Job is disabled/not yet run.
  - secretRef:
      name: {{ include "pvh-app.vaultTokenSecretName" . }}
      optional: true
  {{- end }}
{{- end -}}

{{- define "pvh-app.vaultTokenSecretName" -}}
{{- default (printf "%s-vault-token" .Release.Name) .Values.vault.tokenSecretName -}}
{{- end -}}

{{- define "pvh-app.vaultInitSecretName" -}}
{{- default (printf "%s-vault-init" .Release.Name) .Values.vault.initSecretName -}}
{{- end -}}

{{- define "pvh-app.image.apiGateway" -}}
{{- printf "%s/%s:%s" (required "image.registry is required" .Values.image.registry) .Values.image.apiGatewayRepository (required "image.tag is required" .Values.image.tag) -}}
{{- end -}}

{{- define "pvh-app.image.ingestion" -}}
{{- printf "%s/%s:%s" (required "image.registry is required" .Values.image.registry) .Values.image.ingestionRepository (required "image.tag is required" .Values.image.tag) -}}
{{- end -}}
