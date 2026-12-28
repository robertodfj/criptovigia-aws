# Una red propia con una subred pública. La máquina necesita salir a internet para leer precios, pero nadie entra:
# el grupo de seguridad no tiene ni una regla de entrada. Una NAT Gateway evitaría la IP pública, pero cuesta más
# de 30 $ al mes: para esto no compensa.

data "aws_availability_zones" "disponibles" {
  state = "available"
}

resource "aws_vpc" "red" {
  cidr_block           = "10.20.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = var.nombre }
}

resource "aws_subnet" "publica" {
  vpc_id            = aws_vpc.red.id
  cidr_block        = "10.20.1.0/24"
  availability_zone = data.aws_availability_zones.disponibles.names[0]
  tags              = { Name = "${var.nombre}-publica" }
}

resource "aws_internet_gateway" "salida" {
  vpc_id = aws_vpc.red.id
  tags   = { Name = var.nombre }
}

resource "aws_route_table" "publica" {
  vpc_id = aws_vpc.red.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.salida.id
  }

  tags = { Name = "${var.nombre}-publica" }
}

resource "aws_route_table_association" "publica" {
  subnet_id      = aws_subnet.publica.id
  route_table_id = aws_route_table.publica.id
}

# El tráfico con S3 no pasa por internet, y este tipo de punto de enlace es gratis.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.red.id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.publica.id]
  tags              = { Name = "${var.nombre}-s3" }
}

# El grupo que AWS crea con la red, sin reglas: si alguien lo usa por descuido, no abre nada.
resource "aws_default_security_group" "cerrado" {
  vpc_id = aws_vpc.red.id
}

resource "aws_security_group" "bot" {
  name_prefix = "${var.nombre}-"
  description = "Sin entradas. Solo salidas a HTTPS, repositorios de Ubuntu y correo"
  vpc_id      = aws_vpc.red.id
  tags        = { Name = var.nombre }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_egress_rule" "salidas" {
  for_each = {
    https  = { puerto = 443, para = "Precios, SSM, S3 y CloudWatch" }
    http   = { puerto = 80, para = "Repositorios de Ubuntu, que van firmados" }
    correo = { puerto = 465, para = "Avisos de entrada en la web, por SMTP cifrado" }
  }

  security_group_id = aws_security_group.bot.id
  description       = each.value.para
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = each.value.puerto
  to_port           = each.value.puerto
}
