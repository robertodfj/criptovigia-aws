# Un bot en AWS, de `git push` a producción

Infraestructura, despliegue y vigilancia de un servicio que tiene que estar siempre encendido, en una cuenta de AWS y por céntimos la hora.

El servicio es un bot que simula operaciones con memecoins de Solana. **Usa dinero ficticio**: lee precios públicos y no puede comprar nada de verdad. Lo que se enseña aquí es la plataforma, no la estrategia, que en las pruebas pierde dinero.

![Arquitectura](docs/arquitectura.png)

## Qué hace

- **Infraestructura como código.** Terraform crea la red, la máquina, los permisos, el almacén y las alarmas. Se levanta y se borra con una orden.
- **Despliegue sin claves.** GitHub Actions entra en AWS con OIDC. No hay ninguna clave guardada en GitHub.
- **Vuelta atrás automática.** Cada versión pasa las pruebas en la propia máquina. Si después no arranca, se repone la anterior.
- **Ni un puerto abierto.** No hay SSH. La terminal y el panel web van por Session Manager, con permisos de IAM.
- **Recuperación.** Las carteras se copian a S3 cada hora. Si la máquina desaparece, la nueva pone la última versión y recupera la copia sin tocar nada.
- **Vigilancia de lo que importa.** La alarma no mira si la máquina está encendida, sino si el bot sigue leyendo precios.

## Decisiones

| Decisión | Alternativa | Por qué |
|---|---|---|
| Una EC2 pequeña | ECS o Lambda | Es un solo proceso que guarda estado en SQLite. Un contenedor o una función añaden piezas sin quitar ninguna |
| Subred pública sin entradas | Subred privada con NAT Gateway | La NAT cuesta más de 30 $ al mes. Sin reglas de entrada, la IP pública no expone nada |
| Desplegar con un documento propio de SSM | Dar a GitHub `AWS-RunShellScript` | GitHub solo puede pedir «despliega este commit», no ejecutar lo que quiera |
| Copia de SQLite a S3 | RDS | Son unos megas y perder una hora de simulación da igual |
| Bloqueo del estado en S3 | Tabla de DynamoDB | Terraform ya lo hace solo y la tabla está en retirada |
| Apagado a las 23:30 | Acordarse | Los descuidos en la nube se pagan |

## Seguridad

- Permisos mínimos: la máquina solo toca su carpeta de S3, sus métricas y sus registros.
- IMDSv2 obligatorio, y el bot y la web tienen bloqueado el acceso a las credenciales de la máquina.
- Servicios de systemd sin privilegios, con el sistema de archivos en solo lectura.
- Acciones de GitHub fijadas por commit, y permisos por trabajo.
- Checkov en cada cambio. Las excepciones están en [.checkov.yaml](.checkov.yaml), cada una con su motivo.

## Estructura

```
bot/         el programa, su panel web y sus pruebas (solo Python, sin dependencias)
servidor/    despliegue con vuelta atrás, copias, métricas y servicios de systemd
infra/       Terraform
.github/     pruebas y despliegue
```

## Levantarlo

Hace falta Terraform 1.11 o más nuevo, la CLI de AWS y su complemento de Session Manager.

```bash
cd infra
cp terraform.tfvars.ejemplo terraform.tfvars   # rellénalo
terraform init -backend-config=backend.hcl     # backend.hcl: bucket = "..." y region = "..."
terraform apply
```

Las salidas dicen qué variables poner en GitHub y cómo entrar. Para borrarlo todo, `terraform destroy`.

Encendido cuesta unos 0,015 $ la hora (máquina, IP pública y disco).
