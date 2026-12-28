# Un solo bucket: versiones/ con el código que se despliega y copias/ con las carteras.
resource "aws_s3_bucket" "almacen" {
  bucket        = "${var.nombre}-${data.aws_caller_identity.yo.account_id}-${var.region}"
  force_destroy = true # es una práctica: terraform destroy tiene que poder borrarlo con todo dentro
}

resource "aws_s3_bucket_public_access_block" "almacen" {
  bucket                  = aws_s3_bucket.almacen.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "almacen" {
  bucket = aws_s3_bucket.almacen.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "almacen" {
  bucket = aws_s3_bucket.almacen.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "almacen" {
  bucket     = aws_s3_bucket.almacen.id
  depends_on = [aws_s3_bucket_versioning.almacen]

  rule {
    id     = "caduca"
    status = "Enabled"
    filter {}

    expiration {
      days = 30
    }

    noncurrent_version_expiration {
      noncurrent_days = 7
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

data "aws_iam_policy_document" "solo_cifrado" {
  statement {
    sid       = "SoloConexionesCifradas"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.almacen.arn, "${aws_s3_bucket.almacen.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "almacen" {
  bucket     = aws_s3_bucket.almacen.id
  policy     = data.aws_iam_policy_document.solo_cifrado.json
  depends_on = [aws_s3_bucket_public_access_block.almacen]
}
