terraform {
  required_version = ">= 1.11"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # El nombre del bucket se pasa al iniciar: terraform init -backend-config=backend.hcl
  backend "s3" {
    key          = "criptovigia/terraform.tfstate"
    encrypt      = true
    use_lockfile = true # bloqueo en el propio S3: la tabla de DynamoDB ya no hace falta
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Proyecto    = var.nombre
      Entorno     = "practica"
      Gestionado  = "terraform"
      Repositorio = "${var.github_dueno}/${var.github_repo}"
    }
  }
}

data "aws_caller_identity" "yo" {}
