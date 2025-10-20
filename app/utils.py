

from io import BytesIO
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from django.core.files.base import ContentFile
from .models import Transcript
from django.utils import timezone
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode import code128
from django.contrib.staticfiles import finders
import urllib.parse


def send_sms(to, message):
    try:
        # If Twilio client isn't configured in this environment, skip sending gracefully
        client_obj = globals().get('client')
        twilio_from = globals().get('TWILIO_PHONE_NUMBER')
        if not client_obj or not twilio_from:
            return False, 'Twilio not configured'
        message = client_obj.messages.create(
            body=message,
            from_=twilio_from,
            to=to
        )
        return True, message.sid
    except Exception as e:
        return False, str(e)


def generate_unofficial_transcript_pdf(transcript_request, registrar, base_url=None):
    """Generate a simple unofficial transcript PDF, save it to a Transcript object and return (transcript_obj, pdf_bytes).

    This function writes a small PDF into memory, stores it in the Transcript.file FileField and updates signature flags.
    """
    buffer = BytesIO()
    p = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4

    p.setFont("Helvetica-Bold", 18)
    p.drawCentredString(width / 2, height - 80, "Unofficial Transcript")

    y = height - 140
    student = transcript_request.student
    details = [
        f"Name: {student.name}",
        f"Index Number: {student.index_number}",
        f"Program: {getattr(student.program, 'name', '')}",
        f"Department: {getattr(student.department, 'department', '')}",
        f"Transcript Type: {transcript_request.get_transcript_type_display()}",
        f"Reference Code: {transcript_request.reference_code}",
        f"Date Requested: {transcript_request.date_requested.strftime('%Y-%m-%d %H:%M')}",
    ]
    for line in details:
        p.drawString(100, y, line)
        y -= 20

    p.line(80, y - 10, width - 80, y - 10)
    y -= 60

    # (footer will render signature and QR) -- avoid drawing signature here to prevent duplication

    def draw_footer(canvas_obj):
        try:
            # footer layout
            footer_margin = 40
            sig_w = 180
            sig_h = 60
            page_width, page_height = A4

            # QR placement (right-bottom)
            qr_size = 120
            qr_x = page_width - qr_size - 60
            qr_y = footer_margin

            # Center area for signature and details (middle-bottom)
            center_x = page_width / 2
            sig_x = center_x - (sig_w / 2)
            sig_y = footer_margin

            if registrar and getattr(registrar, 'signature', None):
                sig_field = registrar.signature
                storage = getattr(sig_field, 'storage', None)
                sig_name = getattr(sig_field, 'name', None)
                sig_bytes = None
                if storage and sig_name:
                    try:
                        with storage.open(sig_name, 'rb') as fh:
                            sig_bytes = fh.read()
                    except Exception:
                        sig_bytes = None

                if sig_bytes:
                    from reportlab.lib.utils import ImageReader
                    img = ImageReader(BytesIO(sig_bytes))
                    # draw signature image centered in middle-bottom
                    canvas_obj.drawImage(img, sig_x, sig_y, width=sig_w, height=sig_h, preserveAspectRatio=True, mask='auto')
                    # draw name and faculty under image (centered)
                    canvas_obj.setFont("Helvetica-Bold", 10)
                    canvas_obj.drawCentredString(center_x, sig_y - 14, registrar.name)
                    canvas_obj.setFont("Helvetica", 9)
                    faculty_label = getattr(registrar, 'faculty_name', '')
                    if faculty_label:
                        canvas_obj.drawCentredString(center_x, sig_y - 28, f"{faculty_label} (Registrar)")
                    else:
                        canvas_obj.drawCentredString(center_x, sig_y - 28, "(Registrar)")
                else:
                    canvas_obj.setFont("Helvetica", 10)
                    if getattr(registrar, 'faculty_name', ''):
                        canvas_obj.drawCentredString(center_x, sig_y + sig_h / 2 - 6, f"{registrar.name} - {registrar.faculty_name} (Registrar)")
                    else:
                        canvas_obj.drawCentredString(center_x, sig_y + sig_h / 2 - 6, f"{registrar.name} (Registrar)")

                # QR code on the right: contains a verification URL that opens the verify page when scanned
            try:
                student = transcript_request.student
                index = getattr(student, 'index_number', '')
                ref = transcript_request.reference_code or ''
                import re
                ref_clean = re.sub(r'(?i)^ref[-_]?', '', ref)
                code = f"{index}{ref_clean}"
                if base_url:
                    encoded = urllib.parse.quote(code)
                    qr_payload = f"{base_url.rstrip('/')}/verify/{encoded}/"
                else:
                    qr_payload = code

                qr_y = footer_margin
                qr = QrCodeWidget(qr_payload)
                d = Drawing(qr_size, qr_size)
                d.add(qr)
                renderPDF.draw(d, canvas_obj, qr_x, qr_y)
            except Exception:
                pass
            try:
                note_x = 60
                note_y = footer_margin
                canvas_obj.setFont("Helvetica-Oblique", 9)
                canvas_obj.drawString(note_x, note_y, "Unofficial Transcript - Not for official use")
            except Exception:
                pass
        except Exception:
            pass

    # Draw footer (signature + QR) on the current page before finishing
    try:
        draw_footer(p)
    except Exception:
        pass

    p.showPage()
    p.save()
    buffer.seek(0)
    pdf_bytes = buffer.getvalue()

    # Persist to Transcript model
    transcript_obj, created = Transcript.objects.get_or_create(transcript_request=transcript_request)
    transcript_obj.generated_by = getattr(transcript_request, 'student', None) and (transcript_request.student.name) or 'System'
    transcript_obj.date_generated = timezone.now()
    # mark registrar signature presence on unofficial if registrar chosen
    transcript_obj.registrar_signature = bool(registrar)

    # Save PDF into FileField
    file_name = f"{transcript_request.reference_code}_unofficial.pdf"
    transcript_obj.file.save(file_name, ContentFile(pdf_bytes), save=True)

    return transcript_obj, pdf_bytes


def generate_official_transcript_pdf(transcript_request, include_registrar=True, include_vc=True, base_url=None):
    """Generate an official transcript PDF with Registrar and Vice Chancellor signatures

    - Places signatures/names in the middle-bottom area
    - Places a verification barcode (index|ref_clean) at bottom-right
    - Saves PDF to Transcript.file and updates signature flags
    Returns (transcript_obj, pdf_bytes)
    """
    buffer = BytesIO()
    p = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4

    p.setFont("Helvetica-Bold", 18)
    p.drawCentredString(width / 2, height - 80, "OFFICIAL TRANSCRIPT")

    y = height - 140
    student = transcript_request.student
    details = [
        f"Name: {student.name}",
        f"Index Number: {student.index_number}",
        f"Program: {getattr(student.program, 'name', '')}",
        f"Department: {getattr(student.department, 'department', '')}",
        f"Transcript Type: {transcript_request.get_transcript_type_display()}",
        f"Reference Code: {transcript_request.reference_code}",
        f"Date Requested: {transcript_request.date_requested.strftime('%Y-%m-%d %H:%M')}",
    ]
    p.setFont("Helvetica", 11)
    for line in details:
        p.drawString(100, y, line)
        y -= 18

    p.line(80, y - 10, width - 80, y - 10)

    # Middle-bottom area: Registrar and VC signatures/names
    sig_y = 120
    mid_x = width / 2
    sig_w = 160
    sig_h = 60
    # Registrar on left middle, VC on right middle
    left_x = mid_x - sig_w - 20
    right_x = mid_x + 20

    try:
        if include_registrar:
            reg_path = finders.find('images/registrar.jpg')
            if reg_path:
                p.drawImage(reg_path, left_x, sig_y, width=sig_w, height=sig_h, preserveAspectRatio=True, mask='auto')
            p.setFont('Helvetica-Bold', 10)
            p.drawCentredString(left_x + sig_w/2, sig_y - 14, 'Dr. Ernest Owusu')
            p.setFont('Helvetica', 9)
            p.drawCentredString(left_x + sig_w/2, sig_y - 28, 'Registrar')
    except Exception:
        pass

    try:
        if include_vc:
            vc_path = finders.find('images/vice_chancellor.png')
            if vc_path:
                p.drawImage(vc_path, right_x, sig_y, width=sig_w, height=sig_h, preserveAspectRatio=True, mask='auto')
            p.setFont('Helvetica-Bold', 10)
            p.drawCentredString(right_x + sig_w/2, sig_y - 14, 'Prof. Joseph Mensah')
            p.setFont('Helvetica', 9)
            p.drawCentredString(right_x + sig_w/2, sig_y - 28, 'Vice Chancellor')
    except Exception:
        pass

    # QR / barcode at bottom-right: include verify URL when base_url provided
    try:
        import re
        ref = transcript_request.reference_code or ''
        ref_clean = re.sub(r'(?i)^ref[-_]?','', ref)
        index = getattr(student, 'index_number', '')
        # concatenate index and ref_clean with no separator per requirement
        code = f"{index}{ref_clean}"
        if base_url:
            encoded = urllib.parse.quote(code)
            qr_payload = f"{base_url.rstrip('/')}/verify/{encoded}/"
            # draw QR for better scanning reliability
            qr_size = 100
            from reportlab.graphics.shapes import Drawing
            from reportlab.graphics.barcode.qr import QrCodeWidget
            from reportlab.graphics import renderPDF
            d = Drawing(qr_size, qr_size)
            d.add(QrCodeWidget(qr_payload))
            qr_x = width - qr_size - 60
            qr_y = 40
            renderPDF.draw(d, p, qr_x, qr_y)
        else:
            # fallback to code128 barcode if no base_url available
            data = code
            barcode = code128.Code128(data, barHeight=30, barWidth=0.6)
            barcode_width = barcode.width
            bx = width - barcode_width - 60
            by = 40
            barcode.drawOn(p, bx, by)
    except Exception:
        pass

    p.setFont("Helvetica-Oblique", 9)
    p.drawCentredString(width / 2, 30, "Official Transcript - Catholic University of Ghana")

    p.showPage()
    p.save()
    buffer.seek(0)
    pdf_bytes = buffer.getvalue()

    # Persist
    from .models import Transcript
    transcript_obj, created = Transcript.objects.get_or_create(transcript_request=transcript_request)
    transcript_obj.generated_by = transcript_obj.generated_by or 'Registrar'
    transcript_obj.date_generated = timezone.now()
    transcript_obj.registrar_signature = bool(include_registrar)
    transcript_obj.vc_signature = bool(include_vc)
    # Save file
    file_name = f"{transcript_request.reference_code}_Official.pdf"
    transcript_obj.file.save(file_name, ContentFile(pdf_bytes), save=True)

    return transcript_obj, pdf_bytes
