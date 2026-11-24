{{- define "agentic.name" -}}
{{- .Release.Name | trunc 50 | trimSuffix "-" -}}
{{- end -}}

{{- define "agentic.labels" -}}
app.kubernetes.io/name: agentic
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "agentic.selector" -}}
app.kubernetes.io/name: agentic
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "agentic.image" -}}
{{- printf "%s%s:%s" .root.Values.image.registry .name (.root.Values.image.tag | default .root.Chart.AppVersion) -}}
{{- end -}}

{{- define "agentic.serviceAccount" -}}
{{- if .Values.serviceAccount.create }}{{ include "agentic.name" . }}{{ else }}default{{ end -}}
{{- end -}}

{{/* Pod security: non root everywhere; on OpenShift the SCC assigns the uid. */}}
{{- define "agentic.podSecurity" -}}
runAsNonRoot: true
{{- if not .root.Values.openshift.enabled }}
runAsUser: {{ .uid }}
runAsGroup: 0
fsGroup: 0
{{- end }}
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "agentic.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end -}}

{{- define "agentic.env" -}}
envFrom:
  - configMapRef:
      name: {{ include "agentic.name" . }}-config
  - secretRef:
      name: {{ .Values.existingSecret }}
{{- end -}}

{{- define "agentic.scheduling" -}}
{{- with .Values.imagePullSecrets }}
imagePullSecrets: {{ toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.nodeSelector }}
nodeSelector: {{ toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.tolerations }}
tolerations: {{ toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.affinity }}
affinity: {{ toYaml . | nindent 2 }}
{{- end }}
{{- end -}}
