import os

from photo_uploads import open_upload_image


TUTOR_BASE_URL = (os.environ.get('TUTOR_BASE_URL') or 'http://192.168.0.4:8765').rstrip('/')
WORKSHEET_TOP_MARGIN = 96
WORKSHEET_BOTTOM_MARGIN = 92


def draw_worksheet_qr(canvas, value, label, font_name):
    from reportlab.graphics import renderPDF
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm

    width, height = A4
    size = 25 * mm
    x, y = width - 48 - size, height - 14 - size
    drawing = Drawing(size, size)
    drawing.add(QrCodeWidget(value, barWidth=size, barHeight=size, barBorder=4))
    renderPDF.draw(drawing, canvas, x, y)
    renderPDF.draw(drawing, canvas, 48, 14)
    canvas.setFont(font_name, 8)
    canvas.drawCentredString(x + size / 2, y - 6, label)


def read_qr_codes(file):
    from PIL import ImageOps
    import zxingcpp

    file.seek(0)
    try:
        with open_upload_image(file) as picture:
            original = ImageOps.exif_transpose(picture).convert('L')
            codes = zxingcpp.read_barcodes(original, formats=zxingcpp.BarcodeFormat.QRCode, try_downscale=False)
            result = []
            for code in codes:
                # Decoder angles are clockwise. PIL applies the same magnitude counterclockwise.
                nearest = 90 * round(code.orientation / 90)
                rotation = nearest % 360 if abs(nearest - code.orientation) <= 20 else None
                result.append((code.text.strip(), rotation))
            return result
    except OSError as error:
        raise ValueError('사진을 읽을 수 없어요. JPEG, PNG 또는 HEIC 사진을 다시 올려 주세요.') from error
    finally:
        file.seek(0)


def agreed_rotation(angles):
    distinct = {angle for angle in angles if angle is not None}
    return distinct.pop() if len(distinct) == 1 else None
