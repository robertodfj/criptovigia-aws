output "entrar" {
  description = "Abre una terminal en la máquina, sin SSH."
  value       = "aws ssm start-session --region ${var.region} --target ${aws_instance.bot.id}"
}

output "ver_web" {
  description = "Lleva la web a http://localhost:8787 de tu ordenador."
  value       = "aws ssm start-session --region ${var.region} --target ${aws_instance.bot.id} --document-name AWS-StartPortForwardingSession --parameters portNumber=8787,localPortNumber=8787"
}

# Lo que hay que poner en GitHub, en Settings > Secrets and variables > Actions > Variables
output "variables_de_github" {
  value = {
    AWS_ROL        = aws_iam_role.github.arn
    AWS_REGION     = var.region
    AWS_BUCKET     = aws_s3_bucket.almacen.id
    AWS_MAQUINA    = aws_instance.bot.id
    AWS_DESPLIEGUE = aws_ssm_document.desplegar.name
  }
}
