resource "aws_cloudwatch_log_group" "bot" {
  name              = "/${var.nombre}"
  retention_in_days = 7
}

resource "aws_sns_topic" "avisos" {
  name = "${var.nombre}-avisos"
}

resource "aws_sns_topic_subscription" "correo" {
  topic_arn = aws_sns_topic.avisos.arn
  protocol  = "email"
  endpoint  = var.correo_avisos
}

# El bot apunta cuándo hizo su última lectura. Si pasa de 5 minutos, está colgado aunque la máquina vaya bien.
resource "aws_cloudwatch_metric_alarm" "bot_parado" {
  alarm_name          = "${var.nombre}-parado"
  alarm_description   = "El bot lleva más de 5 minutos sin leer precios."
  namespace           = var.nombre
  metric_name         = "SegundosSinLeer"
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 300
  comparison_operator = "GreaterThanThreshold"
  # Sin datos también es mala señal, salvo que la máquina se apague sola cada noche
  treat_missing_data = var.apagar_de_noche ? "notBreaching" : "breaching"
  alarm_actions      = [aws_sns_topic.avisos.arn]
  ok_actions         = [aws_sns_topic.avisos.arn]
}

resource "aws_cloudwatch_metric_alarm" "maquina_mal" {
  alarm_name          = "${var.nombre}-maquina"
  alarm_description   = "AWS no consigue hablar con la máquina."
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed"
  dimensions          = { InstanceId = aws_instance.bot.id }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 2
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  alarm_actions       = [aws_sns_topic.avisos.arn]
}

# --- apagado nocturno
data "aws_iam_policy_document" "confianza_agenda" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.yo.account_id]
    }
  }
}

data "aws_iam_policy_document" "agenda" {
  statement {
    actions   = ["ec2:StopInstances"]
    resources = [aws_instance.bot.arn]
  }
}

resource "aws_iam_role" "agenda" {
  name               = "${var.nombre}-agenda"
  assume_role_policy = data.aws_iam_policy_document.confianza_agenda.json
}

resource "aws_iam_role_policy" "agenda" {
  name   = "apagar"
  role   = aws_iam_role.agenda.id
  policy = data.aws_iam_policy_document.agenda.json
}

resource "aws_scheduler_schedule" "apagar" {
  name                         = "${var.nombre}-apagar"
  state                        = var.apagar_de_noche ? "ENABLED" : "DISABLED"
  schedule_expression          = "cron(30 23 * * ? *)"
  schedule_expression_timezone = "Europe/Madrid"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = "arn:aws:scheduler:::aws-sdk:ec2:stopInstances"
    role_arn = aws_iam_role.agenda.arn
    input    = jsonencode({ InstanceIds = [aws_instance.bot.id] })
  }
}
