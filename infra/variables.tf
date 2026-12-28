variable "region" {
  type        = string
  default     = "eu-north-1"
  description = "Región de AWS."
}

variable "nombre" {
  type        = string
  default     = "criptovigia"
  description = "Prefijo de todos los recursos."
}

variable "tipo" {
  type        = string
  default     = "t4g.micro"
  description = "Tipo de instancia. Tiene que ser ARM (Graviton): la imagen lo es."

  validation {
    condition     = can(regex("^(t4g|m[678]g|c[678]g)\\.", var.tipo))
    error_message = "Usa un tipo ARM, por ejemplo t4g.micro."
  }
}

variable "correo_avisos" {
  type        = string
  description = "A dónde llegan las alarmas. AWS manda un correo para confirmarlo."
}

variable "apagar_de_noche" {
  type        = bool
  default     = true
  description = "Apaga la máquina a las 23:30, por si se queda encendida sin querer."
}

variable "github_dueno" {
  type        = string
  description = "Usuario u organización de GitHub."
}

variable "github_repo" {
  type        = string
  default     = "criptovigia-aws"
  description = "Nombre del repositorio."
}

# Desde el 15-07-2026, los repositorios nuevos se identifican ante AWS con el nombre y también con estos números.
# Así, si alguien se queda con el nombre de un repositorio borrado, no hereda sus permisos.
variable "github_dueno_id" {
  type        = number
  description = "gh api repos/DUEÑO/REPO --jq .owner.id"
}

variable "github_repo_id" {
  type        = number
  description = "gh api repos/DUEÑO/REPO --jq .id"
}
