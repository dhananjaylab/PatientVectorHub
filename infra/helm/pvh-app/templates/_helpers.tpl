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

{{/* ---- Stage 12.7: render-time parsing of connection strings ---- */}}
{{/* host of a URL / host:port string. args: dict "url" */}}
{{- define "pvh-app.urlHost" -}}
{{- $t := regexReplaceAll "^[^/?]*@" (regexReplaceAll "^[A-Za-z0-9+.-]+://" (toString .url) "") "" -}}
{{- regexFind "^[^:/?]+" $t -}}
{{- end -}}

{{/* explicit port of a URL, else .default. args: dict "url" "default".
Plain regexes, not urlParse: urlParse panics on odd characters in passwords. */}}
{{- define "pvh-app.urlPort" -}}
{{- $t := regexReplaceAll "^[^/?]*@" (regexReplaceAll "^[A-Za-z0-9+.-]+://" (toString .url) "") "" -}}
{{- $hp := regexFind "^[^:/?]+:[0-9]+" $t -}}
{{- if $hp -}}{{- regexFind "[0-9]+$" $hp -}}{{- else -}}{{- .default -}}{{- end -}}
{{- end -}}

{{/* Aiven Postgres port: explicit override, else from DATABASE_URL, else 5432. */}}
{{- define "pvh-app.pgPort" -}}
{{- $o := .Values.networkPolicies.managedServiceEgress.aivenPostgresPort -}}
{{- if $o -}}{{- $o -}}{{- else -}}{{- include "pvh-app.urlPort" (dict "url" .Values.secrets.DATABASE_URL "default" 5432) -}}{{- end -}}
{{- end -}}

{{/* Comma-separated broker ports; brokers without ports use Kafka's 9092 default. */}}
{{- define "pvh-app.kafkaPorts" -}}
{{- $o := .Values.networkPolicies.managedServiceEgress.aivenKafkaPort -}}
{{- $ports := list -}}
{{- range $b := splitList "," (toString .Values.env.KAFKA_BROKERS) -}}
{{- $broker := trim $b -}}
{{- if $broker -}}
{{- $p := regexFind "[0-9]+$" (regexFind ":[0-9]+$" $broker) -}}
{{- if not $p -}}{{- $p = "9092" -}}{{- end -}}
{{- $ports = append $ports $p -}}
{{- end -}}
{{- end -}}
{{- if $o -}}{{- $o -}}{{- else if $ports -}}{{- join "," (uniq $ports) -}}{{- else -}}9092{{- end -}}
{{- end -}}

{{/* Comma-separated unique broker hostnames from KAFKA_BROKERS ("" if unset). */}}
{{- define "pvh-app.kafkaHosts" -}}
{{- $hosts := list -}}
{{- range $b := splitList "," (toString .Values.env.KAFKA_BROKERS) -}}
{{- $x := regexFind "^[^:]+" (trim $b) -}}
{{- if $x -}}{{- $hosts = append $hosts $x -}}{{- end -}}
{{- end -}}
{{- join "," (uniq $hosts) -}}
{{- end -}}

{{/* Keycloak's DB port: explicit, else the Aiven Postgres port. */}}
{{- define "pvh-app.keycloakDbPort" -}}
{{- if .Values.keycloak.db.port -}}{{- .Values.keycloak.db.port -}}{{- else -}}{{- include "pvh-app.pgPort" . -}}{{- end -}}
{{- end -}}

{{/* Broad 0.0.0.0/0-on-port egress rule to Aiven (+ optional vector-cloud
extra ports). Emits nothing when disabled or when FQDN egress replaces it.
args: dict "root" $ "pg" bool "kafka" bool "extra" bool */}}
{{- define "pvh-app.managedEgress" -}}
{{- $mse := .root.Values.networkPolicies.managedServiceEgress -}}
{{- if and $mse.enabled (not .root.Values.networkPolicies.fqdnEgress.enabled) -}}
- to:
    - ipBlock:
        cidr: 0.0.0.0/0
  ports:
    {{- if .pg }}
    - protocol: TCP
      port: {{ include "pvh-app.pgPort" .root }}
    {{- end }}
    {{- if .kafka }}
    {{- range (splitList "," (include "pvh-app.kafkaPorts" .root)) }}
    - protocol: TCP
      port: {{ . }}
    {{- end }}
    {{- end }}
    {{- if .extra }}
    {{- range $mse.extraTcpPorts }}
    - protocol: TCP
      port: {{ . }}
    {{- end }}
    {{- end }}
{{- end -}}
{{- end -}}

{{/* ---- Stage 12.7: Kafka TLS files ---- */}}
{{- define "pvh-app.kafkaTlsSecretName" -}}
{{- default (printf "%s-kafka-tls" (include "pvh-app.fullname" .)) .Values.kafkaTls.secretName -}}
{{- end -}}

{{- define "pvh-app.kafkaTlsVolumeMounts" -}}
{{- if .Values.kafkaTls.enabled }}
- name: kafka-tls
  mountPath: {{ .Values.kafkaTls.mountPath }}
  readOnly: true
{{- end }}
{{- end -}}

{{- define "pvh-app.kafkaTlsVolumes" -}}
{{- if .Values.kafkaTls.enabled }}
- name: kafka-tls
  secret:
    secretName: {{ include "pvh-app.kafkaTlsSecretName" . }}
    defaultMode: 0440
{{- end }}
{{- end -}}
