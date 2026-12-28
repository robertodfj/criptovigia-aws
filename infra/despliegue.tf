# GitHub entra sin claves: enseña un documento firmado que dice qué repositorio y qué entorno es, y AWS le da
# credenciales que caducan en una hora.
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "confianza_github" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    # Solo este repositorio y solo desde el entorno «produccion», que en GitHub pide tu visto bueno
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values = [
        "repo:${var.github_dueno}@${var.github_dueno_id}/${var.github_repo}@${var.github_repo_id}:environment:produccion",
      ]
    }
  }
}

resource "aws_iam_role" "github" {
  name                 = "${var.nombre}-github"
  assume_role_policy   = data.aws_iam_policy_document.confianza_github.json
  max_session_duration = 3600
}

# La única orden que GitHub puede dar a la máquina. No acepta más que el identificador de un commit.
resource "aws_ssm_document" "desplegar" {
  name            = "${var.nombre}-desplegar"
  document_type   = "Command"
  document_format = "JSON"

  content = jsonencode({
    schemaVersion = "2.2"
    description   = "Despliega una versión del bot"
    parameters = {
      version = {
        type           = "String"
        description    = "Commit que se despliega"
        allowedPattern = "^[0-9a-f]{40}$"
      }
    }
    mainSteps = [{
      action = "aws:runShellScript"
      name   = "desplegar"
      inputs = {
        timeoutSeconds = "900"
        runCommand     = ["/usr/local/bin/bot-desplegar {{ version }}"]
      }
    }]
  })
}

data "aws_iam_policy_document" "github" {
  statement {
    sid       = "SubirVersiones"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.almacen.arn}/versiones/*"]
  }

  statement {
    sid       = "PedirElDespliegue"
    actions   = ["ssm:SendCommand"]
    resources = [aws_ssm_document.desplegar.arn, aws_instance.bot.arn]
  }

  statement {
    sid       = "VerComoHaIdo"
    actions   = ["ssm:GetCommandInvocation"]
    resources = ["*"] # esta acción no admite recursos
  }
}

resource "aws_iam_role_policy" "github" {
  name   = "desplegar"
  role   = aws_iam_role.github.id
  policy = data.aws_iam_policy_document.github.json
}
