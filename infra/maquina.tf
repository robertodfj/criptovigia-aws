# La última Ubuntu 24.04 para ARM. Canonical publica aquí su identificador.
data "aws_ssm_parameter" "ubuntu" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id"
}

resource "aws_instance" "bot" {
  ami                         = data.aws_ssm_parameter.ubuntu.insecure_value
  instance_type               = var.tipo
  subnet_id                   = aws_subnet.publica.id
  vpc_security_group_ids      = [aws_security_group.bot.id]
  associate_public_ip_address = true
  ebs_optimized               = true
  iam_instance_profile        = aws_iam_instance_profile.maquina.name

  # Sin key_name: no hay SSH. Se entra con Session Manager, que deja registro y no abre puertos.

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2: un fallo en la web no puede robar las credenciales con un simple GET
    http_put_response_hop_limit = 1
  }

  credit_specification {
    cpu_credits = "standard" # en t4g lo normal es «unlimited», que cobra si se pasa de CPU
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 10
    encrypted   = true
  }

  user_data_replace_on_change = true
  user_data = templatefile("${path.module}/arranque.sh.tftpl", {
    bucket    = aws_s3_bucket.almacen.id
    region    = var.region
    nombre    = var.nombre
    registro  = aws_cloudwatch_log_group.bot.name
    desplegar = file("${path.module}/../servidor/desplegar.py")
  })

  tags = { Name = var.nombre }

  lifecycle {
    ignore_changes = [ami] # una Ubuntu nueva no debe cambiar la máquina en mitad de un despliegue
  }

  # Al arrancar ya tiene que poder leer el bucket y salir a internet
  depends_on = [aws_iam_role_policy.maquina, aws_route_table_association.publica, aws_vpc_security_group_egress_rule.salidas]
}
