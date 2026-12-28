# Lo que puede hacer la máquina: su propio trabajo y nada más.
data "aws_iam_policy_document" "confianza_ec2" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "maquina" {
  name               = "${var.nombre}-maquina"
  assume_role_policy = data.aws_iam_policy_document.confianza_ec2.json
}

# Para entrar con Session Manager y recibir despliegues.
resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.maquina.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "maquina" {
  statement {
    sid       = "LeerVersiones"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.almacen.arn}/versiones/*"]
  }

  statement {
    sid       = "GuardarYRecuperarCopias"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.almacen.arn}/copias/*"]
  }

  # Sin esto, S3 responde «prohibido» en vez de «no existe» cuando aún no hay copias.
  statement {
    sid       = "SaberSiExisten"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.almacen.arn]
  }

  statement {
    sid       = "MandarMetricas"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"] # esta acción no admite recursos: se limita por espacio de nombres

    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = [var.nombre]
    }
  }

  statement {
    sid       = "MandarRegistros"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
    resources = ["${aws_cloudwatch_log_group.bot.arn}:*"]
  }
}

resource "aws_iam_role_policy" "maquina" {
  name   = "bot"
  role   = aws_iam_role.maquina.id
  policy = data.aws_iam_policy_document.maquina.json
}

resource "aws_iam_instance_profile" "maquina" {
  name = "${var.nombre}-maquina"
  role = aws_iam_role.maquina.name
}
