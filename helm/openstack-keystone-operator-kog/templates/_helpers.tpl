{{/*
Expand the name of the chart.
*/}}
{{- define "openstack-keystone-operator-kog.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "openstack-keystone-operator-kog.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Chart label.
*/}}
{{- define "openstack-keystone-operator-kog.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels.
*/}}
{{- define "openstack-keystone-operator-kog.labels" -}}
helm.sh/chart: {{ include "openstack-keystone-operator-kog.chart" . }}
{{ include "openstack-keystone-operator-kog.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels.
*/}}
{{- define "openstack-keystone-operator-kog.selectorLabels" -}}
app.kubernetes.io/name: {{ include "openstack-keystone-operator-kog.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Auth-bridge resource name.
*/}}
{{- define "openstack-keystone-operator-kog.authBridgeName" -}}
{{- printf "%s-auth-bridge" (include "openstack-keystone-operator-kog.fullname" .) | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
In-cluster URL the generated controller should hit instead of the real
upstream Keystone endpoint. The auth-bridge listens here and rewrites
headers before forwarding to .Values.authBridge.upstreamUrl.
*/}}
{{- define "openstack-keystone-operator-kog.authBridgeUrl" -}}
http://{{ include "openstack-keystone-operator-kog.authBridgeName" . }}.{{ .Release.Namespace }}.svc.cluster.local:{{ .Values.authBridge.service.port }}
{{- end -}}

{{/*
"true" unless authBridge.callerToken.required is exactly false. A missing or null value counts as required.
*/}}
{{- define "openstack-keystone-operator-kog.callerTokenRequired" -}}
{{- $ct := .Values.authBridge.callerToken | default dict -}}
{{- if ne (toString (get $ct "required")) "false" -}}true{{- end -}}
{{- end }}

{{/*
"true" when the chart makes the caller token's Secret: the token is required and create is not exactly false.
*/}}
{{- define "openstack-keystone-operator-kog.callerTokenCreate" -}}
{{- $ct := .Values.authBridge.callerToken | default dict -}}
{{- if and (include "openstack-keystone-operator-kog.callerTokenRequired" .) (ne (toString (get $ct "create")) "false") -}}true{{- end -}}
{{- end }}

{{/*
The Secret with the accepted caller tokens, in the release's namespace. Its default name follows the credentials Secret, which is
known before an install or an upgrade, so the Secret can be there first.
A name of more than 240 characters is cut and gets a hash of the whole, so that two long names stay two.
*/}}
{{- define "openstack-keystone-operator-kog.callerTokenSecret" -}}
{{- $c := .Values.authBridge.openrcSecret | default .Values.authBridge.cloudsSecret -}}
{{- get (.Values.authBridge.callerToken | default dict) "secretName" | default (printf "%s-caller-token" (ternary (printf "%s-%s" ($c | trunc 231 | trimAll "-.") ($c | sha256sum | trunc 8)) $c (gt (len $c) 240))) -}}
{{- end }}

{{/*
The ServiceAccount, Role and RoleBinding that make this Secret, and the beginning of the Job's name.
*/}}
{{- define "openstack-keystone-operator-kog.callerTokenJobName" -}}
{{- printf "%s-token" (include "openstack-keystone-operator-kog.authBridgeName" . | trunc 48 | trimSuffix "-") -}}
{{- end }}
