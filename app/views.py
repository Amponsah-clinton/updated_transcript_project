# metascholar
# Meta
import csv
import hashlib
import hmac
import json
import openpyxl
import secrets
import unicodedata
import urllib.parse
import uuid
from datetime import datetime, timedelta
from io import BytesIO, TextIOWrapper
import requests
from reportlab.graphics.barcode import code128
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import login, logout, views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.db.models import OuterRef, Prefetch, Q, Subquery
from django.http import (
    FileResponse,
    HttpResponse,
    HttpResponseNotFound,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.http import urlsafe_base64_decode
import http.client
from django.urls import reverse
from django.utils.text import slugify
from django.views.decorators.csrf import csrf_exempt
from django.core.mail import send_mail, EmailMultiAlternatives
from .forms import (
    BulkStudentUploadForm,
    CustomSignupForm,
    FeeClearanceForm,
    PasswordResetConfirmForm,
    PasswordResetRequestForm,
    PaymentForm,
    StaffSignupForm,
    StudentForm,
    StudentUploadForm,
    TranscriptApprovalForm,
    TranscriptForm,
    TranscriptRequestForm,
    TranscriptStatusForm,
)
from .models import (
    Department,
    FacultyRegistrar,
    FeeClearance,
    PasswordResetCode,
    Payment,
    Program,
    StaffProfile,
    Student,
    StudentProfile,
    Transcript,
    TranscriptApproval,
    TranscriptRequest,
    TranscriptStatus,
)
from .utils import generate_unofficial_transcript_pdf


def student_list(request):
    students = StudentProfile.objects.select_related('user').all().order_by('index_number')
    return render(request, "student_list.html", {"students": students})


def student_detail(request, pk):
    student = get_object_or_404(Student, pk=pk)
    requests = student.requests.all()
    return render(request, 'student_detail.html', {
        'student': student,
        'requests': requests
    })


@login_required
def request_transcript(request):
    profile = StudentProfile.objects.select_related('student').filter(user=request.user).first()
    if not profile or not profile.student:
        messages.error(request, "No student record found for your account.")
        return redirect('student_dashboard')

    student = profile.student

    existing_request = TranscriptRequest.objects.filter(
        student=student, payment_made=True, transcript_type__isnull=True
    ).first()

    if request.method == "POST":
        if request.POST.get("reference"):
            reference = request.POST.get("reference")
            headers = {"Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}"}
            verify_url = f"https://api.paystack.co/transaction/verify/{reference}"
            res = requests.get(verify_url, headers=headers).json()

            if res.get("status") and res["data"]["status"] == "success":
                transcript = TranscriptRequest.objects.create(
                    student=student,
                    payment_made=True,
                    payment_reference=reference,
                    reference_code=f"REF-{uuid.uuid4().hex[:8].upper()}",
                    amount=100.00,
                )
                messages.success(request, "Payment successful! You can now complete your transcript request.")
                return redirect("request_transcript")
            else:
                messages.error(request, "Payment verification failed. Please try again.")
                return redirect("request_transcript")

        elif existing_request:
            form = TranscriptRequestForm(request.POST, instance=existing_request)
            if 'student' in form.fields:
                form.fields.pop('student')

            if form.is_valid():
                transcript_request = form.save(commit=False)
                transcript_request.student = student
                transcript_request.save()

                TranscriptStatus.objects.create(
                    transcript_request=transcript_request,
                    stage='pending',
                    updated_by='System Auto',
                    remarks='Transcript request submitted after payment.'
                )

                student_email = request.user.email  
                subject = "Transcript Request Submitted"
                message = (
                    f"Dear {student.name},\n\n"
                    "Your transcript request has been successfully submitted "
                    "and forwarded to the Accounts Office for processing.\n\n"
                    "You will be notified as it progresses through approval.\n\n"
                    "Thank you for using the Transcript Portal.\n\n"
                    "Best regards,\nTranscript Office"
                )
                try:
                    send_mail(
                        subject,
                        message,
                        settings.DEFAULT_FROM_EMAIL,
                        [student_email],
                        fail_silently=True,
                    )
                except Exception as e:
                    print(f"Error sending student email: {e}")


                accounts_office_email = getattr(settings, 'ACCOUNTS_OFFICE_EMAIL', None)
                if accounts_office_email:
                    staff_subject = "New Transcript Request - Forwarded to Accounts Office"
                    staff_message = (
                        f"A new transcript request has been submitted by {student.name} ({student.index_number}).\n"
                        f"Reference Code: {transcript_request.reference_code}\n\n"
                        "Please log in to the Transcript Portal to process the request.\n\n"
                        "Transcript Office System"
                    )
                    try:
                        send_mail(
                            staff_subject,
                            staff_message,
                            settings.DEFAULT_FROM_EMAIL,
                            [accounts_office_email],
                            fail_silently=True,
                        )
                    except Exception as e:
                        print(f"Error sending accounts office email: {e}")

                messages.success(request, "Transcript request submitted successfully and forwarded to Accounts Office.")
                return redirect('student_detail', pk=student.id)
            else:
                messages.error(request, "Please correct the errors below.")
        else:
            messages.error(request, "Please make payment first.")
            return redirect("request_transcript")

    else:
        form = TranscriptRequestForm(instance=existing_request) if existing_request else None
        if form and 'student' in form.fields:
            form.fields.pop('student')

    return render(request, "request_transcript.html", {
        "student": student,
        "form": form,
        "existing_request": existing_request,
        "paystack_public_key": settings.PAYSTACK_PUBLIC_KEY,
        "amount": 100 * 100, 
    })


@csrf_exempt
@login_required
def init_transcript_payment(request):
    if request.method == "POST":
        amount = 100 * 100  # GHS 100 converted to pesewas
        email = request.user.email

        headers = {
            "Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}",
            "Content-Type": "application/json"
        }
        data = {
            "email": email,
            "amount": amount,
            "callback_url": request.build_absolute_uri('/transcript/payment/verify/')
        }
        response = requests.post("https://api.paystack.co/transaction/initialize", headers=headers, json=data)
        res_data = response.json()

        if res_data.get('status'):
            return JsonResponse({
                "authorization_url": res_data['data']['authorization_url'],
                "reference": res_data['data']['reference']
            })
        return JsonResponse({"error": "Payment initialization failed"}, status=400)


@login_required
def verify_transcript_payment(request):
    reference = request.GET.get('reference')
    if not reference:
        messages.error(request, "Missing payment reference.")
        return redirect('request_transcript')

    headers = {"Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}"}
    response = requests.get(f"https://api.paystack.co/transaction/verify/{reference}", headers=headers)
    res_data = response.json()

    if res_data.get('status') and res_data['data']['status'] == 'success':
        # store verification in session temporarily
        request.session['payment_made'] = True
        messages.success(request, "Payment successful! You can now submit your transcript request.")
        return redirect('request_transcript')
    else:
        messages.error(request, "Payment verification failed. Try again.")
        return redirect('request_transcript')





def safe_str(value):
    """
    Convert any text or bytes safely to a clean UTF-8 string.
    Removes invalid characters so UnicodeDecodeError never occurs.
    """
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="ignore")
    try:
        return unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode("utf-8", "ignore")
    except Exception:
        return str(value).encode("utf-8", "ignore").decode("utf-8", "ignore")


def safe_send_mail(subject, message, recipient):
    """
    Send mail safely with automatic encoding fix.
    """
    try:
        send_mail(
            safe_str(subject),
            safe_str(message),
            settings.EMAIL_HOST_USER,
            [safe_str(recipient)],
            fail_silently=True,
        )
    except Exception as e:
        print(f"Email send error (ignored): {e}")


def get_student_email(student):
    """Resolve the student's user email via direct link or StudentProfile fallback."""
    try:
        if getattr(student, 'user', None) and getattr(student.user, 'email', None):
            return student.user.email
        sp = StudentProfile.objects.select_related('user').filter(student=student).first()
        if sp and getattr(sp.user, 'email', None):
            return sp.user.email
    except Exception:
        pass
    return None


def email_student(subject, message_body, student, attachment=None):
    """Send an email to the student; optionally attach (filename, content_bytes, mimetype)."""
    recipient = get_student_email(student)
    if not recipient:
        return False
    try:
        msg = EmailMultiAlternatives(
            subject=safe_str(subject),
            body=safe_str(message_body),
            from_email=settings.EMAIL_HOST_USER,
            to=[safe_str(recipient)],
        )
        if attachment:
            file_name, content_bytes, mime_type = attachment
            msg.attach(file_name, content_bytes, mime_type or 'application/octet-stream')
        msg.send(fail_silently=True)
        return True
    except Exception as e:
        print(f"Email to student failed: {e}")
        return False



@login_required
def update_payment(request, pk):
    transcript_request = get_object_or_404(TranscriptRequest, pk=pk)
    staff = StaffProfile.objects.filter(user=request.user, role='accounts_office').first()
    if not staff:
        messages.error(request, "Only Accounts Office staff can verify or process payments.")
        return redirect('staff_dashboard')
    if transcript_request.transcript_type == 'unofficial':
        if request.method == 'POST':
            action = request.POST.get('action')
            remarks = request.POST.get('remarks', '')
            if action == 'forward_exams':
                transcript_request.payment_made = True
                transcript_request.save(update_fields=['payment_made'])

                TranscriptStatus.objects.create(
                    transcript_request=transcript_request,
                    stage='exams_office',
                    updated_by=request.user.get_full_name() or request.user.username,
                    remarks=f"Forwarded to Exams Office for unofficial transcript generation. {remarks}"
                )
                student = transcript_request.student
                try:
                    # Prefer helper which resolves StudentProfile/user emails and handles attachments
                    try:
                        from .views import email_student
                    except Exception:
                        email_student = globals().get('email_student')

                    message_body = (
                        f"Dear {student.name},\n\nYour unofficial transcript request (Reference: {transcript_request.reference_code}) has been forwarded to the Exams Office for generation.\n\nBest regards,\nAcademic Records Office"
                    )

                    email_sent = False
                    try:
                        if callable(email_student):
                            email_sent = bool(email_student("Transcript Forwarded to Exams Office", message_body, student))
                    except Exception:
                        email_sent = False

                    # Fallback: try to resolve a direct recipient (user.email or StudentProfile) and send via send_mail
                    if not email_sent:
                        recipient = None
                        try:
                            recipient = getattr(getattr(student, 'user', None), 'email', None)
                        except Exception:
                            recipient = None

                        if not recipient:
                            try:
                                sp = StudentProfile.objects.select_related('user').filter(student=student).first()
                                if sp and getattr(sp.user, 'email', None):
                                    recipient = sp.user.email
                            except Exception:
                                recipient = None

                        if recipient:
                            try:
                                send_mail(
                                    "Transcript Forwarded to Exams Office",
                                    message_body,
                                    settings.DEFAULT_FROM_EMAIL,
                                    [recipient],
                                    fail_silently=True,
                                )
                            except Exception as e:
                                print(f"Email (forward to exams fallback) failed: {e}")
                except Exception as e:
                    print(f"Email (forward to exams) failed: {e}")

                messages.success(request, "Forwarded to Exams Office for transcript generation.")
                return redirect('request_detail', pk=transcript_request.id)

        return render(request, 'clear_student.html', {
            'transcript_request': transcript_request,
            'unofficial_mode': True,
        })


    if request.method == 'POST':
        form = FeeClearanceForm(request.POST, request.FILES)
        if form.is_valid():
            clearance, _ = FeeClearance.objects.get_or_create(transcript_request=transcript_request)
            clearance.cleared = form.cleaned_data.get('cleared')
            clearance.owes = form.cleaned_data.get('owes')
            clearance.amount_owed = form.cleaned_data.get('amount_owed')
            clearance.remarks = form.cleaned_data.get('remarks')
            clearance.officer_name = request.user.get_full_name() or request.user.username
            invoice_file = form.cleaned_data.get('invoice_file') or request.FILES.get('invoice_file')
            if invoice_file:
                clearance.invoice_file = invoice_file
            clearance.save()

            student = transcript_request.student
            recipient = getattr(student.user, 'email', None)

            if clearance.cleared:
                transcript_request.payment_made = True
                transcript_request.save(update_fields=['payment_made'])

                TranscriptStatus.objects.create(
                    transcript_request=transcript_request,
                    stage='accounts_office',
                    updated_by=clearance.officer_name,
                    remarks='Payment verified and forwarded to Registrar for official transcript generation.'
                )

                try:
                    message_body = (
                        f"Dear {student.name},\n\nYour payment has been verified by the Accounts Office. "
                        f"Your request has been forwarded to the Registrar for official transcript generation.\n\n"
                        f"Reference: {transcript_request.reference_code}\n\nBest regards,\nAcademic Records Office"
                    )

                    # Try central helper first
                    email_sent = False
                    try:
                        email_sent = bool(email_student("Transcript Payment Verified", message_body, student))
                    except Exception:
                        email_sent = False

                    # Fallback: resolve recipient directly from student.user or StudentProfile
                    if not email_sent:
                        recipient = None
                        try:
                            recipient = getattr(getattr(student, 'user', None), 'email', None)
                        except Exception:
                            recipient = None

                        if not recipient:
                            try:
                                sp = StudentProfile.objects.select_related('user').filter(student=student).first()
                                if sp and getattr(sp.user, 'email', None):
                                    recipient = sp.user.email
                            except Exception:
                                recipient = None

                        if recipient:
                            try:
                                send_mail(
                                    "Transcript Payment Verified",
                                    message_body,
                                    settings.DEFAULT_FROM_EMAIL,
                                    [recipient],
                                    fail_silently=True,
                                )
                            except Exception as e:
                                print(f"Email (payment verified fallback) failed: {e}")

                except Exception as e:
                    print(f"Email (payment verified) failed: {e}")

                messages.success(request, "Payment verified and forwarded to Registrar.")

            else:
                transcript_request.payment_made = False
                transcript_request.save(update_fields=['payment_made'])

                TranscriptStatus.objects.create(
                    transcript_request=transcript_request,
                    stage='accounts_office',
                    updated_by=clearance.officer_name,
                    remarks='Payment disapproved — student owes outstanding fees.'
                )

                if recipient:
                    attachment = None
                    try:
                        if clearance.invoice_file and hasattr(clearance.invoice_file, 'path'):
                            import mimetypes, os
                            file_path = clearance.invoice_file.path
                            file_name = os.path.basename(file_path)
                            mime_type, _ = mimetypes.guess_type(file_path)
                            with open(file_path, 'rb') as fh:
                                file_bytes = fh.read()
                            attachment = (file_name, file_bytes, mime_type or 'application/pdf')
                    except Exception:
                        attachment = None

                    message_body = (
                        f"Dear {student.name},\n\nYour transcript payment has been disapproved because you still owe fees. "
                        f"Please find the attached invoice or contact the Accounts Office to resolve this issue.\n\n"
                        f"Reference: {transcript_request.reference_code}\n\nBest regards,\nAcademic Records Office"
                    )
                    try:
                        from .views import email_student
                    except Exception:
                        email_student = globals().get('email_student')
                    if attachment:
                        email_student("Transcript Payment Rejected - Outstanding Fees", message_body, student, attachment=attachment)
                    else:
                        email_student("Transcript Payment Rejected - Outstanding Fees", message_body, student)

                messages.warning(request, "Student owes fees. Transcript disapproved and student notified.")

            return redirect('request_detail', pk=transcript_request.id)

    else:
        form = FeeClearanceForm()

    return render(request, 'clear_student.html', {
        'form': form,
        'transcript_request': transcript_request,
    })




def update_status(request, pk):
    transcript_request = get_object_or_404(TranscriptRequest, pk=pk)
    staff = StaffProfile.objects.filter(user=request.user, role='registrar').first()
    if not staff:
        messages.error(request, "Only Registrar can update status.")
        return redirect('staff_dashboard')
    if request.method == 'POST':
        form = TranscriptStatusForm(request.POST)
        if form.is_valid():
            status = form.save(commit=False)
            status.transcript_request = transcript_request
            status.updated_on = timezone.now()
            status.updated_by = staff.user.get_full_name() or staff.user.username
            status.save()
            messages.success(request, "Status updated successfully!")
            return redirect('request_detail', pk=transcript_request.id)
    else:
        form = TranscriptStatusForm()
    return render(request, 'update_status.html', {
        'form': form,
        'transcript_request': transcript_request
    })



def generate_transcript(request, pk):
    transcript_request = get_object_or_404(TranscriptRequest, pk=pk)
    if request.user.is_staff:
        staff = StaffProfile.objects.filter(user=request.user, role='exams_office').first()
        if not staff:
            messages.error(request, "Only Exams Office staff can generate transcripts.")
            return redirect('staff_dashboard')
    if request.method == 'POST':
        form = TranscriptForm(request.POST, request.FILES)
        if form.is_valid():
            transcript = form.save(commit=False)
            transcript.transcript_request = transcript_request
            transcript.save()

            TranscriptStatus.objects.create(
                transcript_request=transcript_request,
                stage='exams_office',
                updated_by=transcript.generated_by,
                remarks='Transcript generated and ready for review.'
            )

            messages.success(request, "Transcript generated successfully!")
            return redirect('request_detail', pk=transcript_request.id)
    else:
        form = TranscriptForm()
    return render(request, 'generate_transcript.html', {
        'form': form,
        'transcript_request': transcript_request
    })

from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages
from django.core.mail import send_mail
from django.conf import settings
from django.contrib.auth.decorators import login_required
from io import BytesIO
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from django.core.files.base import ContentFile
from .models import TranscriptRequest, TranscriptStatus, Transcript


def render_transcript_pdf_bytes(transcript_request, request):
    """Render a full transcript PDF (bytes) similar to staff preview.
    Includes signatures where available and a QR verification code.
    """
    from io import BytesIO
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import A4
    from django.contrib.staticfiles import finders
    import os

    buffer = BytesIO()
    p = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    student = transcript_request.student

    # Try to resolve a registrar object used in preview (optional)
    registrar_obj = None
    try:
        import re
        st = transcript_request.statuses.filter(stage='exams_office').first()
        if st and st.remarks:
            m = re.search(r'Registrar used:\s*(.+)', st.remarks)
            if m:
                reg_name = m.group(1).strip()
                from .models import FacultyRegistrar
                registrar_obj = FacultyRegistrar.objects.filter(name__iexact=reg_name).first()
    except Exception:
        registrar_obj = None

    # Draw content (based on batch_views.generate_transcript_preview)
    if transcript_request.transcript_type == 'unofficial':
        p.setFont("Helvetica-Bold", 18)
        p.drawCentredString(width / 2, height - 80, "Unofficial Transcript")
    else:
        p.setFont("Helvetica-Bold", 18)
        p.drawCentredString(width / 2, height - 80, "OFFICIAL TRANSCRIPT")

    p.setFont("Helvetica", 12)
    y = height - 140
    details = [
        f"Name: {student.name}",
        f"Index Number: {student.index_number}",
        f"Program: {student.program.name}",
        f"Department: {student.department.department}",
        f"Transcript Type: {transcript_request.get_transcript_type_display()}",
        f"Reference Code: {transcript_request.reference_code}",
        f"Date Requested: {transcript_request.date_requested.strftime('%Y-%m-%d %H:%M')}",
    ]
    for line in details:
        p.drawString(100, y, line)
        y -= 20

    p.line(80, y - 10, width - 80, y - 10)

    sig_y = 120
    sig_w = 180
    sig_h = 60
    center_x = width / 2
    sig_x = center_x - (sig_w / 2)

    if transcript_request.transcript_type == 'unofficial':
        try:
            if registrar_obj and getattr(registrar_obj, 'signature', None):
                storage = getattr(registrar_obj.signature, 'storage', None)
                sig_name = getattr(registrar_obj.signature, 'name', None)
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
                    p.drawImage(img, sig_x, sig_y, width=sig_w, height=sig_h, preserveAspectRatio=True, mask='auto')
                    p.setFont("Helvetica-Bold", 10)
                    p.drawCentredString(center_x, sig_y - 14, registrar_obj.name)
                    p.setFont("Helvetica", 9)
                    faculty_label = getattr(registrar_obj, 'faculty_name', '')
                    if faculty_label:
                        p.drawCentredString(center_x, sig_y - 28, f"{faculty_label} (Registrar)")
                    else:
                        p.drawCentredString(center_x, sig_y - 28, "(Registrar)")
                else:
                    p.setFont("Helvetica", 10)
                    if registrar_obj:
                        p.drawCentredString(center_x, sig_y + sig_h / 2 - 6, f"{registrar_obj.name} - {getattr(registrar_obj, 'faculty_name', '')} (Registrar)")
                    else:
                        p.drawCentredString(center_x, sig_y + sig_h / 2 - 6, "Registrar (not selected)")
        except Exception:
            pass
    else:
        x_positions = [180, 360]
        reg_img = finders.find('images/registrar.jpg')
        vc_img = finders.find('images/vice_chancellor.png')
        try:
            if reg_img and os.path.exists(reg_img):
                p.drawImage(reg_img, x_positions[0], sig_y, width=120, height=60, preserveAspectRatio=True, mask='auto')
            p.setFont("Helvetica-Bold", 10)
            p.drawCentredString(x_positions[0] + 60, sig_y - 16, 'Dr. Ernest Owusu')
            p.setFont("Helvetica", 9)
            p.drawCentredString(x_positions[0] + 60, sig_y - 30, 'Registrar')
        except Exception:
            pass
        try:
            if vc_img and os.path.exists(vc_img):
                p.drawImage(vc_img, x_positions[1], sig_y, width=120, height=60, preserveAspectRatio=True, mask='auto')
            p.setFont("Helvetica-Bold", 10)
            p.drawCentredString(x_positions[1] + 60, sig_y - 16, 'Prof. Joseph Mensah')
            p.setFont("Helvetica", 9)
            p.drawCentredString(x_positions[1] + 60, sig_y - 30, 'Vice Chancellor')
        except Exception:
            pass

    # QR code
    try:
        from reportlab.graphics.shapes import Drawing
        from reportlab.graphics.barcode.qr import QrCodeWidget
        try:
            import re
            ref = transcript_request.reference_code or ''
            ref_clean = re.sub(r'(?i)^ref[-_]?','', ref)
            index = getattr(student, 'index_number', '')
            code = f"{index}{ref_clean}"
            base_url = request.build_absolute_uri('/')[:-1]
            import urllib.parse
            encoded = urllib.parse.quote(code)
            qr_payload = f"{base_url}/verify/{encoded}/"

            qr_size = 80
            qr_x = width - qr_size - 40
            qr_y = 40
            qr = QrCodeWidget(qr_payload)
            d = Drawing(qr_size, qr_size)
            d.add(qr)
            from reportlab.graphics import renderPDF
            renderPDF.draw(d, p, qr_x, qr_y)
        except Exception:
            pass
    except Exception:
        pass

    p.showPage()
    p.save()
    buffer.seek(0)
    return buffer.getvalue()

@login_required
def registrar_action(request, pk):
    """
    Registrar handles transcript requests:
    - Approve or Disapprove transcripts.
    - Remarks and attachments optional.
    """
    transcript_request = get_object_or_404(TranscriptRequest, id=pk)
    staff = request.user

    if request.method == 'POST':
        action = request.POST.get('action')

        # ✅ APPROVE TRANSCRIPT
        if action == 'approve':
            TranscriptStatus.objects.create(
                transcript_request=transcript_request,
                stage='approved',
                remarks=f"Approved by {staff.get_full_name() or staff.username}",
                updated_by=staff.get_full_name() or staff.username,
            )

            transcript_request.status = 'approved'
            transcript_request.save()

            student = transcript_request.student

            # Ensure transcript object exists and persist a full PDF if missing
            try:
                transcript_obj, created = Transcript.objects.get_or_create(
                    transcript_request=transcript_request,
                    defaults={'generated_by': staff.get_full_name() or staff.username},
                )

                if not transcript_obj.file:
                    try:
                        pdf_bytes = render_transcript_pdf_bytes(transcript_request, request)
                        safe_name = student.name.replace(" ", "_").replace("/", "_")
                        file_name = f"{safe_name}_Transcript.pdf"
                        transcript_obj.file.save(file_name, ContentFile(pdf_bytes))
                    except Exception as e:
                        print(f"Failed to build/save final PDF on approval: {e}")

                transcript_obj.registrar_signature = True
                transcript_obj.save()
            except Exception as e:
                print(f"[Registrar Approval Error] {e}")

            # --- Notify student (use helper which resolves emails via StudentProfile) ---
            try:
                subject = "Transcript Approved"
                message = (
                    f"Dear {student.name},\n\n"
                    f"Your transcript request ({transcript_request.reference_code}) has been approved by the Registrar. "
                    f"You can download your transcript from your dashboard.\n\n"
                    f"Best regards,\nAcademic Records Office"
                )
                email_sent = False
                try:
                    # Try to attach the persisted transcript file if available
                    attachment = None
                    try:
                        if transcript_obj and getattr(transcript_obj, 'file', None):
                            tf = transcript_obj.file
                            tf.open('rb')
                            file_bytes = tf.read()
                            tf.close()
                            import os, mimetypes
                            filename = os.path.basename(tf.name) or f"{student.name.replace(' ', '_')}_Transcript.pdf"
                            mime_type, _ = mimetypes.guess_type(filename)
                            attachment = (filename, file_bytes, mime_type or 'application/pdf')
                    except Exception:
                        attachment = None

                    email_sent = email_student(subject, message, student, attachment=attachment)
                except Exception:
                    email_sent = False

                if not email_sent:
                    # fallback to any available email on the student/user
                    recipient = getattr(student, 'email', None) or getattr(getattr(student, 'user', None), 'email', None)
                    if recipient:
                        try:
                            # If attachment exists, use EmailMultiAlternatives directly
                            if attachment:
                                try:
                                    msg = EmailMultiAlternatives(subject, message, settings.DEFAULT_FROM_EMAIL, [recipient])
                                    msg.attach(attachment[0], attachment[1], attachment[2])
                                    msg.send(fail_silently=True)
                                except Exception:
                                    send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=True)
                            else:
                                send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=True)
                        except Exception:
                            pass
            except Exception as e:
                print(f"[Email Notification Error] {e}")

            messages.success(request, "Transcript approved successfully.")
            return redirect("staff_dashboard")

        elif action == 'reject':
            comments = request.POST.get('comments', '').strip()

            # Accept an optional attachment uploaded by the registrar when rejecting
            attach = request.FILES.get('attachment') if request.FILES else None
            TranscriptStatus.objects.create(
                transcript_request=transcript_request,
                stage='rejected',
                remarks=comments or f"Disapproved by {staff.get_full_name() or staff.username}",
                updated_by=staff.get_full_name() or staff.username,
                attachment=attach
            )

            transcript_request.status = 'rejected'
            transcript_request.save()

            try:
                student = transcript_request.student
                subject = "Transcript Request Disapproved"
                message = (
                    f"Dear {student.name},\n\n"
                    f"Your transcript request ({transcript_request.reference_code}) has been disapproved by the Registrar.\n\n"
                    f"Remarks: {comments or 'No remarks provided.'}\n\n"
                    f"Best regards,\nAcademic Records Office"
                )
                email_sent = False
                try:
                    # Attach status attachment (if any) to the disapproval email
                    attachment = None
                    try:
                        latest = transcript_request.statuses.order_by('-updated_on').first()
                        if latest and getattr(latest, 'attachment', None):
                            a = latest.attachment
                            a.open('rb')
                            a_bytes = a.read()
                            a.close()
                            import os, mimetypes
                            a_name = os.path.basename(a.name) or f"rejection_{transcript_request.reference_code}.pdf"
                            a_type, _ = mimetypes.guess_type(a_name)
                            attachment = (a_name, a_bytes, a_type or 'application/octet-stream')
                    except Exception:
                        attachment = None

                    email_sent = email_student(subject, message, student, attachment=attachment)
                except Exception:
                    email_sent = False

                if not email_sent:
                    recipient = getattr(student, 'email', None) or getattr(getattr(student, 'user', None), 'email', None)
                    if recipient:
                        try:
                            if attachment:
                                try:
                                    msg = EmailMultiAlternatives(subject, message, settings.DEFAULT_FROM_EMAIL, [recipient])
                                    msg.attach(attachment[0], attachment[1], attachment[2])
                                    msg.send(fail_silently=True)
                                except Exception:
                                    send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=True)
                            else:
                                send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=True)
                        except Exception:
                            pass
            except Exception as e:
                print(f"[Disapproval Email Error] {e}")

            messages.warning(request, "Transcript disapproved successfully.")
            return redirect("staff_dashboard")

    context = {
        'transcript_request': transcript_request,
    }
    return render(request, 'registrar_action.html', context)





from django.shortcuts import render, redirect
from .forms import FacultyRegistrarForm

def add_faculty_registrar(request):
    if request.method == 'POST':
        form = FacultyRegistrarForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            return redirect('faculty_registrar_list')  # You can change this URL later
    else:
        form = FacultyRegistrarForm()
    return render(request, 'faculty_registrar_form.html', {'form': form})



def approve_transcript(request, pk):
    transcript = get_object_or_404(Transcript, pk=pk)
    if request.method == 'POST':
        form = TranscriptApprovalForm(request.POST)
        if form.is_valid():
            approval = form.save(commit=False)
            approval.transcript = transcript
            approval.date_approved = timezone.now()
            approval.save()

            TranscriptStatus.objects.create(
                transcript_request=transcript.transcript_request,
                stage='approved' if approval.approved else 'rejected',
                updated_by=approval.approved_by,
                remarks=approval.remarks or ''
            )
            messages.success(request, "Transcript approval updated successfully!")

            try:
                tr = transcript.transcript_request
                student = tr.student
                if approval.approved:
                    subject = "Your Official Transcript is Approved"
                    message_body = (
                        f"Dear {student.name},\n\n"
                        f"Your official transcript has been approved by the Registrar. The PDF is attached for your records.\n\n"
                        f"Reference: {tr.reference_code}\n\n"
                        f"Best regards,\n"
                        f"Academic Records Office"
                    )
                    try:
                        buffer = BytesIO()
                        p = canvas.Canvas(buffer, pagesize=A4)
                        width, height = A4
                        p.setFont("Helvetica-Bold", 18)
                        p.drawCentredString(width / 2, height - 80, "OFFICIAL TRANSCRIPT")
                        y = height - 140
                        details = [
                            f"Name: {student.name}",
                            f"Index Number: {student.index_number}",
                            f"Program: {student.program.name}",
                            f"Department: {student.department.department}",
                            f"Transcript Type: {tr.get_transcript_type_display()}",
                            f"Reference Code: {tr.reference_code}",
                            f"Date Requested: {tr.date_requested.strftime('%Y-%m-%d %H:%M')}",
                        ]
                        for line in details:
                            p.drawString(100, y, line)
                            y -= 20
                        p.line(80, y - 10, width - 80, y - 10)
                        p.setFont("Helvetica-Oblique", 9)
                        p.drawCentredString(width / 2, 40, "Approved by Registrar")
                        p.showPage()
                        p.save()
                        buffer.seek(0)
                        safe_name = student.name.replace(" ", "_").replace("/", "_")
                        file_name = f"{safe_name}_Transcript.pdf"
                        # Save the finalized PDF to the Transcript.file as well as email it
                        try:
                            # Save file to the transcript model (create if missing)
                            if not hasattr(tr, 'transcript'):
                                # If this TranscriptRequest has no Transcript record, create one
                                transcript_obj, created = Transcript.objects.get_or_create(
                                    transcript_request=tr,
                                    defaults={
                                        'generated_by': approval.approved_by or 'Registrar',
                                    },
                                )
                            else:
                                transcript_obj = tr.transcript

                            # Persist the PDF bytes to the filefield
                            transcript_obj.file.save(file_name, ContentFile(buffer.getvalue()))
                            transcript_obj.registrar_signature = True
                            transcript_obj.save()
                        except Exception as e:
                            print(f"Failed to save approved transcript file: {e}")

                        # Email the student with attachment (fall back handled inside email_student)
                        email_student(subject, message_body, student, attachment=(file_name, buffer.getvalue(), 'application/pdf'))
                    except Exception as e:
                        print(f"Failed to build final PDF for email: {e}")
                        email_student(subject, message_body, student)
                else:
                    subject = "Transcript Rejected"
                    message_body = (
                        f"Dear {student.name},\n\n"
                        f"Your transcript was not approved by the Registrar.\n"
                        f"Remarks: {approval.remarks or 'No remarks provided.'}\n\n"
                        f"Reference: {tr.reference_code}\n\n"
                        f"Please check your dashboard for details.\n\n"
                        f"Best regards,\n"
                        f"Academic Records Office"
                    )
                    email_student(subject, message_body, student)
            except Exception as e:
                print(f"Email from Registrar step failed: {e}")
            return redirect('request_detail', pk=transcript.transcript_request.id)
    else:
        form = TranscriptApprovalForm()
    return render(request, 'approve_transcript.html', {
        'form': form,
        'transcript': transcript
    })


def request_detail(request, pk):
    transcript_request = get_object_or_404(TranscriptRequest, pk=pk)
    statuses = transcript_request.statuses.all()
    # Compute a template-safe boolean for whether the transcript is approved.
    # Doing this in the view avoids calling QuerySet methods with args in templates.
    transcript_approved = False
    try:
        transcript_approved = bool(
            getattr(transcript_request, 'transcript', None) and
            transcript_request.statuses.filter(stage='approved').exists()
        )
    except Exception:
        transcript_approved = False

    # Determine whether the current user is a linked student and whether they may download the invoice
    profile = None
    is_student_user = False
    can_download_invoice = False
    try:
        if request.user.is_authenticated:
            profile = StudentProfile.objects.select_related('student').filter(user=request.user).first()
            is_student_user = bool(profile and profile.student)
            clearance = getattr(transcript_request, 'fee_clearance', None)
            can_download_invoice = bool(profile and profile.student == transcript_request.student and clearance and clearance.invoice_file)
            # Also determine staff role for staff users so templates can show staff-only controls
            staff_role = None
            if request.user.is_staff:
                sp = StaffProfile.objects.filter(user=request.user).first()
                staff_role = sp.role.lower() if sp and getattr(sp, 'role', None) else None
    except Exception:
        # If anything goes wrong determining profile/invoice access, default to False
        is_student_user = False
        can_download_invoice = False

    # Only show the update status control to registrar staff users
    show_update = False
    try:
        show_update = True if locals().get('staff_role', None) == 'registrar' else False
    except Exception:
        show_update = False

    return render(request, 'request_detail_fixed.html', {
        'transcript_request': transcript_request,
        'statuses': statuses,
        'transcript_approved': transcript_approved,
        'is_student_user': is_student_user,
        'can_download_invoice': can_download_invoice,
        'show_update_status': show_update,
        'staff_role': locals().get('staff_role', None),
    })


def add_department(request):
    if request.method == "POST":
        dept_name = request.POST.get("department")
        hod_name = request.POST.get("HoD")
        Department.objects.create(department=dept_name, HoD=hod_name)
        return redirect("department_list")  
    return render(request, "add_department.html")




@login_required
def student_generate_transcript(request, pk):
    transcript_request = get_object_or_404(TranscriptRequest, pk=pk)
    profile = StudentProfile.objects.select_related('student').filter(user=request.user).first()
    if not profile or profile.student != transcript_request.student:
        messages.error(request, "You don't have permission to generate this transcript.")
        return redirect('student_approved_transcripts')

    approved = transcript_request.statuses.filter(stage='approved').exists() or (
        getattr(getattr(transcript_request, 'transcript', None), 'transcript_request', None) and getattr(transcript_request, 'transcript', None)
    )
    if not approved:
        messages.error(request, "This request is not approved yet.")
        return redirect('student_approved_transcripts')

    transcript_obj = getattr(transcript_request, 'transcript', None)
    if transcript_obj and transcript_obj.file:
        messages.info(request, "Transcript PDF is already available.")
        return redirect('student_approved_transcripts')

    try:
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
            f"Program: {student.program.name}",
            f"Department: {student.department.department}",
            f"Transcript Type: {transcript_request.get_transcript_type_display()}",
            f"Reference Code: {transcript_request.reference_code}",
            f"Date Requested: {transcript_request.date_requested.strftime('%Y-%m-%d %H:%M')}",
        ]
        for line in details:
            p.drawString(100, y, line)
            y -= 20
        p.line(80, y - 10, width - 80, y - 10)
        p.setFont("Helvetica-Oblique", 9)
        p.drawCentredString(width / 2, 40, "Approved by Registrar")
        p.showPage()
        p.save()
        buffer.seek(0)

        safe_name = student.name.replace(" ", "_").replace("/", "_")
        file_name = f"{safe_name}_Transcript.pdf"

        if not transcript_obj:
            transcript_obj, created = Transcript.objects.get_or_create(
                transcript_request=transcript_request,
                defaults={'generated_by': request.user.get_full_name() or request.user.username}
            )

        transcript_obj.file.save(file_name, ContentFile(buffer.getvalue()))
        transcript_obj.registrar_signature = True
        transcript_obj.save()

        messages.success(request, "Transcript PDF generated and saved. It will appear in the list now.")
    except Exception as e:
        print(f"Error generating transcript for student: {e}")
        messages.error(request, "Failed to generate transcript PDF. Contact support.")

    return redirect('student_approved_transcripts')

def send_sms(request):
    conn = http.client.HTTPSConnection("textflow-sms-api.p.rapidapi.com")

    payload = json.dumps({
        "data": {
            "phone_number": "+233556105897",
            "text": "Hello Clinton! This is a test SMS from your Django app.",
            "api_key": settings.TEXTFLOW_API_KEY
        }
    })

    headers = {
        'x-rapidapi-key': settings.RAPIDAPI_KEY,
        'x-rapidapi-host': "textflow-sms-api.p.rapidapi.com",
        'Content-Type': "application/json"
    }

    conn.request("POST", "/send-sms", payload, headers)
    res = conn.getresponse()
    data = res.read()

    return JsonResponse({
        "message": "SMS sent successfully",
        "response": data.decode("utf-8")
    })



def department_list(request):
    departments = Department.objects.all().order_by('department') 
    return render(request, "department_list.html", {"departments": departments})

def add_department(request):
    if request.method == "POST":
        dept_name = request.POST.get("department")
        hod_name = request.POST.get("HoD")
        if dept_name and hod_name:
            Department.objects.create(department=dept_name, HoD=hod_name)
        return redirect("department_list")
    return render(request, "add_department.html")


def update_department(request, pk):
    dept = get_object_or_404(Department, pk=pk)
    if request.method == "POST":
        dept.department = request.POST.get("department")
        dept.HoD = request.POST.get("HoD")
        dept.save()
        return redirect("department_list")
    return render(request, "update_department.html", {"dept": dept})

def delete_department(request, pk):
    dept = get_object_or_404(Department, pk=pk)
    if request.method == "POST":
        dept.delete()
        return redirect("department_list")
    return render(request, "delete_department.html", {"dept": dept})




def signup_view(request):
    if request.method == "POST":
        form = CustomSignupForm(request.POST)
        if form.is_valid():
            user = form.save(commit=False)
            user.is_staff = False
            user.save()
            StudentProfile.objects.create(user=user, index_number=form.cleaned_data["index_number"], phone=form.cleaned_data["phone"])
            login(request, user)
            messages.success(request, "Account created successfully!")
            return redirect("student_dashboard")
        else:
            messages.error(request, "Please fix the errors below.")
    else:
        form = CustomSignupForm()
    return render(request, "signup.html", {"form": form})

class DebugPasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    """A subclassed PasswordResetConfirmView that logs UID/token checks for debugging.

    This view should be used in development only to understand why tokens may be rejected.
    """
    def dispatch(self, request, *args, **kwargs):
        uidb64 = kwargs.get('uidb64')
        token = kwargs.get('token')
        try:
            uid = urlsafe_base64_decode(uidb64).decode()
            user = User.objects.filter(pk=uid).first()
            user_email = getattr(user, 'email', None) if user else None
        except Exception:
            uid = None
            user = None
            user_email = None

        try:
            print(f"[DebugPasswordReset] dispatch uidb64={uidb64} uid={uid} email={user_email} token={token}")
            token_ok = bool(user and default_token_generator.check_token(user, token))
            print(f"[DebugPasswordReset] token valid: {token_ok}")
        except Exception as e:
            print(f"[DebugPasswordReset] token check failed: {e}")

        return super().dispatch(request, *args, **kwargs)


def password_reset_request(request):
    """Handles password reset email or student ID submission."""
    if request.method == 'POST':
        if 'email' in request.POST and 'csrfmiddlewaretoken' in request.POST and len(request.POST) <= 3:
            email = request.POST.get('email', '').strip().lower()
            form = PasswordResetRequestForm({'email': email})
        else:
            form = PasswordResetRequestForm(request.POST)

        if form.is_valid():
            raw = form.cleaned_data['email'].strip()
            user = None
            resolved_email = None

            # Determine if it's an email or student index number
            if '@' in raw:
                resolved_email = raw.lower()
                user = User.objects.filter(email__iexact=resolved_email).first()
            else:
                sp = StudentProfile.objects.select_related('user').filter(index_number__iexact=raw).first()
                if sp and getattr(sp, 'user', None):
                    user = sp.user
                    resolved_email = getattr(user, 'email', None)

            if user:
                # Generate and store a reset code
                code = secrets.token_urlsafe(16)
                expires = timezone.now() + timedelta(minutes=15)
                pr = PasswordResetCode.objects.create(user=user, code=code, expires_at=expires)

                print(f"[PasswordReset] Created code id={pr.id}, user={user.email}, code={pr.code}, expires={pr.expires_at}")

                # Identify student if possible
                sp2 = StudentProfile.objects.filter(user=user).first()
                identifier = sp2.index_number if sp2 and getattr(sp2, 'index_number', None) else resolved_email

                # Build reset URL
                confirm_url = request.build_absolute_uri(
                    f"{reverse('app_password_reset_confirm')}?code={urllib.parse.quote_plus(pr.code)}&id={urllib.parse.quote_plus(identifier)}"
                )

                subject = 'Password reset code'
                message = (
                    f"Use this code to reset your password (valid for 15 minutes):\n\n{pr.code}\n\n"
                    f"Or click this link:\n{confirm_url}\n\n"
                    f"If you didn’t request this, ignore this message."
                )

                # Try to send email
                try:
                    send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [resolved_email], fail_silently=True)
                    print(f"[PasswordReset] Email sent to {resolved_email}")
                except Exception as e:
                    print(f"[PasswordReset] Email sending failed: {e}")

                return render(request, 'registration/password_reset_sent.html', {
                    'email': form.cleaned_data.get('email'),
                    'identifier': identifier,
                })

    else:
        form = PasswordResetRequestForm()

    return render(request, 'registration/password_reset_request.html', {'form': form})


def password_reset_confirm(request):
    """Verifies the reset code and allows setting a new password."""
    if request.method == 'POST':
        form = PasswordResetConfirmForm(request.POST)
        if form.is_valid():
            raw_code = form.cleaned_data['code'].strip()
            identifier = (form.cleaned_data.get('email_or_index') or '').strip()

            # Handle URL encoding and decoding variations
            candidates = {raw_code}
            try:
                candidates.add(urllib.parse.unquote(raw_code))
                candidates.add(urllib.parse.unquote_plus(raw_code))
            except Exception:
                pass
            if ' ' in raw_code:
                candidates.add(raw_code.replace(' ', '+'))

            resolved_user = None
            if identifier:
                if '@' in identifier:
                    resolved_user = User.objects.filter(email__iexact=identifier).first()
                else:
                    sp = StudentProfile.objects.filter(index_number__iexact=identifier).select_related('user').first()
                    if sp and getattr(sp, 'user', None):
                        resolved_user = sp.user

            print(f"[PasswordReset] Confirm attempt: identifier='{identifier}', candidates={list(candidates)}")
            if resolved_user:
                print(f"[PasswordReset] Resolved user: {resolved_user.email}")

            # Try to find a matching reset code
            pr = None
            for c in candidates:
                if not c:
                    continue
                qs = PasswordResetCode.objects.filter(code=c, used=False)
                if resolved_user:
                    qs = qs.filter(user=resolved_user)
                pr_candidate = qs.select_related('user').first()
                if pr_candidate:
                    pr = pr_candidate
                    print(f"[PasswordReset] Found code id={pr.id}, user={pr.user.email}, used={pr.used}, expires={pr.expires_at}")
                    break

            # Check code validity
            if pr and pr.is_valid():
                print(f"[PasswordReset] Code valid. Updating password for {pr.user.email}")
                user = pr.user
                new_password = form.cleaned_data['new_password1']
                user.set_password(new_password)
                user.save()
                pr.used = True
                pr.save()
                return render(request, 'registration/password_reset_complete.html')

            # Handle invalid code
            print(f"[PasswordReset] Invalid code or expired. Now={timezone.now()}, Expires={getattr(pr, 'expires_at', None)}")
            form.add_error('code', 'Invalid or expired code. Please request a new password reset.')

    else:
        # Prefill form with GET params (for auto entry from email link)
        initial = {}
        code_param = request.GET.get('code') or request.GET.get('c')
        id_param = request.GET.get('id') or request.GET.get('identifier')
        if code_param:
            initial['code'] = code_param.strip()
        if id_param:
            initial['email_or_index'] = id_param.strip()
        form = PasswordResetConfirmForm(initial=initial)

    return render(request, 'registration/password_reset_confirm.html', {'form': form})

def login_view(request):
    message = None

    if request.method == "POST":
        credential = request.POST.get("credential", "").strip()
        password = request.POST.get("password", "").strip()
        user = None

        if "@" in credential:
            user = User.objects.filter(email__iexact=credential).first()
        else:
            profile = (
                StudentProfile.objects.filter(index_number__iexact=credential).first()
                or StudentProfile.objects.filter(phone__iexact=credential).first()
                or StaffProfile.objects.filter(staff_id__iexact=credential).first()
            )
            if profile:
                user = profile.user

        if user and user.check_password(password):
            login(request, user)

            subject = "Welcome Back to the Transcript Portal"
            message_body = (
                f"Hello {user.username},\n\n"
                f"Welcome back! You successfully logged into the Transcript Request Portal on "
                f"{timezone.now().strftime('%Y-%m-%d %H:%M:%S')}.\n\n"
                "You can now manage your transcript requests or check your dashboard for updates.\n\n"
                "Best regards,\n"
                "Academic Records Office"
            )

            try:
                send_mail(
                    subject,
                    message_body,
                    settings.EMAIL_HOST_USER,
                    [user.email],
                    fail_silently=True,
                )
            except Exception as e:
                print(f"Email sending failed: {e}")

            return redirect("staff_dashboard" if user.is_staff else "student_dashboard")

        message = "Invalid credentials"

    return render(request, "login.html", {"message": message})



@login_required
def logout_view(request):
    logout(request)
    return redirect("login")


def profile_pic(request):
    return render(request, 'profile_pic.html')

@staff_member_required  
def create_staff(request):
    if not request.user.is_superuser:
        messages.error(request, "Only superusers can create staff accounts.")
        return redirect('staff_dashboard')
    if request.method == "POST":
        form = StaffSignupForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Staff account created successfully.")
            return redirect("login")
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        form = StaffSignupForm()
    return render(request, "staff/create_staff.html", {"form": form})


from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.db.models import OuterRef, Subquery, Prefetch
from django.utils import timezone

from .models import (
    StudentProfile,
    Student,
    TranscriptRequest,
    Transcript,
    TranscriptStatus,
)


@login_required
def student_dashboard(request):
    # Redirect staff users to staff dashboard
    if request.user.is_staff:
        return redirect('staff_dashboard')

    # Try to get student's profile and related info
    profile = StudentProfile.objects.select_related(
        'student', 'student__program', 'student__department'
    ).filter(user=request.user).first()

    student = None
    requests_qs = TranscriptRequest.objects.none()

    if profile:
        student = profile.student

        # Attempt to auto-link student record by index number if missing
        if not student and profile.index_number:
            linked_student = Student.objects.select_related('program', 'department').filter(
                index_number=profile.index_number
            ).first()
            if linked_student:
                profile.student = linked_student
                profile.save(update_fields=['student'])
                student = linked_student

        # If student exists, fetch their transcript requests
        if student:
            requests_qs = (
                TranscriptRequest.objects.filter(student=student)
                .order_by('-date_requested')
                .prefetch_related(
                    'statuses',
                    'selections__batch',
                    Prefetch('transcript', queryset=Transcript.objects.filter(file__isnull=False)),
                    'fee_clearance',
                )
            )

    # ----- BUILD REQUEST DATA -----
    requests_data = []
    for req in requests_qs:
        latest_status = req.statuses.order_by('-updated_on', '-id').first()
        fc = getattr(req, 'fee_clearance', None)
        payment_made = getattr(req, 'payment_made', False)

        # ----- PAYMENT STATUS -----
        if not fc:
            payment_label = ("Awaiting Review", "info")
        else:
            owes = getattr(fc, 'owes', False)
            cleared = getattr(fc, 'cleared', False)
            amount_owed = getattr(fc, 'amount_owed', None)

            if owes and not payment_made:
                payment_label = (f"Outstanding: GHS {amount_owed or '—'}", "warning")
            elif owes and payment_made and not cleared:
                payment_label = ("Paid - Awaiting Verification", "info")
            elif payment_made and cleared:
                payment_label = ("Paid & Cleared", "success")
            else:
                payment_label = ("No Payment Required", "light")

        # ----- PROCESSING STATUS -----
        if latest_status:
            stage_map = {
                'pending': ("Awaiting Review", "info"),
                'accounts_office': ("At Accounts Office", "warning"),
                'exams_office': ("At Exams Office", "primary"),
                'registrar': ("At Registrar", "secondary"),
                'approved': ("Approved", "success"),
                'rejected': (f"Disapproved by {latest_status.updated_by}", "danger"),
            }
            processing_label = stage_map.get(
                latest_status.stage,
                ((latest_status.stage or "Processing").title(), "dark")
            )
        else:
            processing_label = ("Awaiting Processing", "secondary")

        # ----- WHO PROCESSED -----
        try:
            if latest_status and not hasattr(latest_status, 'processed_by'):
                pb = getattr(latest_status, 'updated_by', None)
                if not pb and getattr(latest_status, 'user', None):
                    pb = getattr(latest_status.user, 'get_full_name', lambda: None)() or getattr(latest_status.user, 'username', None)
                latest_status.processed_by = pb
        except Exception:
            pass

        # ----- TRANSCRIPT & DOWNLOAD LOGIC -----
        transcript_obj = getattr(req, 'transcript', None)
        has_file = transcript_obj and transcript_obj.file

        # ✅ Fixed: Only allow download if transcript file exists
        download_ready = False
        if has_file:
            if req.transcript_type == 'unofficial':
                download_ready = latest_status and latest_status.stage == 'exams_office'
            else:
                download_ready = latest_status and latest_status.stage in ['approved', 'registrar']

        # ----- REJECTION DETAILS -----
        rejection_details = None
        rejection_file = None
        if latest_status and latest_status.stage == "rejected":
            rejection_details = latest_status.remarks
            if hasattr(latest_status, 'attachment') and latest_status.attachment:
                rejection_file = latest_status.attachment.url

        # ----- BUILD ENTRY -----
        requests_data.append({
            'request': req,
            'latest_status': latest_status,
            'payment_label': payment_label[0],
            'payment_badge': payment_label[1],
            'processing_label': processing_label[0],
            'processing_badge': processing_label[1],
            'download_ready': download_ready,
            'transcript_file': transcript_obj.file.url if has_file else None,
            'rejection_details': rejection_details,
            'rejection_file': rejection_file,
        })

    # ----- APPROVED TRANSCRIPTS -----
    approved_transcripts = []
    new_approved = False
    if student:
        latest_status_subquery = TranscriptStatus.objects.filter(
            transcript_request=OuterRef('pk')
        ).order_by('-updated_on')

        approved_transcripts = Transcript.objects.select_related('transcript_request').filter(
            transcript_request__student=student,
            file__isnull=False,
            transcript_request__statuses__stage=Subquery(latest_status_subquery.values('stage')[:1]),
        ).filter(
            transcript_request__statuses__stage='approved'
        ).distinct().order_by('-date_generated')

        recent = timezone.now() - timezone.timedelta(hours=24)
        new_approved = approved_transcripts.filter(date_generated__gte=recent).exists()

    # ----- CONTEXT -----
    context = {
        'profile': profile,
        'student': student,
        'requests_data': requests_data,
        'approved_transcripts': approved_transcripts,
        'new_approved': new_approved,
    }

    return render(request, "student_dashboard.html", context)



@login_required
@staff_member_required
def staff_dashboard(request):
    profile = StaffProfile.objects.filter(user=request.user).first()
    role = profile.role.lower() if profile and getattr(profile, 'role', None) else None

    accounts_pending = accounts_processed = accounts_rejected = accounts_forwarded = []
    exams_queue = exams_processed = []
    registrar_pending = registrar_disapproved = []
    official_transcripts = unofficial_transcripts = []

    if role == 'accounts_office':
        accounts_pending = (
            TranscriptRequest.objects.select_related('student', 'fee_clearance')
            .filter(transcript__isnull=True)
            .filter(Q(fee_clearance__isnull=True) | Q(payment_made=True, fee_clearance__cleared=False))
            .exclude(statuses__stage='exams_office')
            .order_by('-date_requested')
        )

        accounts_processed = (
            TranscriptRequest.objects.select_related('student', 'fee_clearance')
            .filter(fee_clearance__cleared=True)
            .exclude(statuses__stage__in=['exams_office', 'registrar', 'approved', 'dispatched', 'rejected'])
            .distinct()
            .order_by('-date_requested')
        )

        accounts_rejected = (
            TranscriptRequest.objects.select_related('student', 'fee_clearance')
            .filter(fee_clearance__owes=True)
            .order_by('-date_requested')
        )

        accounts_forwarded = (
            TranscriptRequest.objects.select_related('student', 'fee_clearance')
            .filter(Q(fee_clearance__cleared=True) | Q(statuses__stage='exams_office'))
            .distinct()
            .order_by('-date_requested')
        )

    elif role == 'exams_office':
        exams_queue = (
            TranscriptRequest.objects.select_related('student', 'fee_clearance')
            .filter(transcript__isnull=True)
            .filter(Q(statuses__stage='exams_office') | Q(payment_made=True, fee_clearance__cleared=True))
            .exclude(statuses__stage__in=['registrar', 'approved', 'dispatched', 'rejected'])
            .distinct()
            .order_by('-date_requested')
        )

        exams_processed = (
            TranscriptRequest.objects.select_related('student', 'fee_clearance', 'transcript')
            .filter(Q(statuses__stage__in=['registrar', 'approved', 'dispatched', 'rejected']) | Q(transcript__isnull=False))
            .distinct()
            .order_by('-date_requested')
        )

        unofficial_transcripts = list(Transcript.objects.select_related('transcript_request__student').filter(
            transcript_request__transcript_type='unofficial',
            file__isnull=False
        ).order_by('-date_generated'))

        official_transcripts = list(Transcript.objects.select_related('transcript_request__student').filter(
            registrar_signature=True,
            transcript_request__transcript_type='official',
            file__isnull=False
        ).order_by('-date_generated'))

        included_unoff_ids = {t.transcript_request.id for t in unofficial_transcripts if getattr(t, 'transcript_request', None)}
        extra_unoff_qs = TranscriptRequest.objects.filter(
            transcript_type='unofficial',
            statuses__stage__in=['exams_office', 'approved']
        ).exclude(id__in=included_unoff_ids).distinct().order_by('-date_requested')
        for req in extra_unoff_qs:
            unofficial_transcripts.append(req)

        included_off_ids = {t.transcript_request.id for t in official_transcripts if getattr(t, 'transcript_request', None)}
        extra_off_qs = TranscriptRequest.objects.filter(
            transcript_type='official',
            statuses__stage__in=['registrar', 'approved']
        ).exclude(id__in=included_off_ids).distinct().order_by('-date_requested')
        for req in extra_off_qs:
            official_transcripts.append(req)

    elif role == 'registrar':
        latest_status = TranscriptStatus.objects.filter(transcript_request=OuterRef('pk')).order_by('-updated_on')

        registrar_pending = (
            TranscriptRequest.objects.select_related('student', 'fee_clearance', 'transcript')
            .filter(
                statuses__stage='registrar',
                statuses__updated_on=Subquery(latest_status.values('updated_on')[:1])
            )
            .order_by('-date_requested')
        )

        registrar_disapproved = (
            TranscriptRequest.objects.select_related('student', 'fee_clearance', 'transcript')
            .filter(
                statuses__stage='rejected',
                statuses__updated_on=Subquery(latest_status.values('updated_on')[:1])
            )
            .order_by('-date_requested')
        )
        # Official transcripts: only include those whose request is for an official transcript
        official_transcripts = Transcript.objects.select_related('transcript_request__student').filter(
            transcript_request__transcript_type='official'
        ).filter(
            Q(registrar_signature=True) | Q(transcript_request__statuses__stage='approved')
        ).filter(file__isnull=False).distinct().order_by('-date_generated')

        # Unofficial transcripts: only include those whose request is for an unofficial transcript
        unofficial_qs = Transcript.objects.select_related('transcript_request__student').filter(
            transcript_request__transcript_type='unofficial',
            file__isnull=False
        ).order_by('-date_generated')

        # Prevent a transcript_request from appearing in both lists (defensive)
        try:
            official_ids = list(official_transcripts.values_list('transcript_request_id', flat=True)) if hasattr(official_transcripts, 'values_list') else [getattr(t.transcript_request, 'id', None) for t in official_transcripts]
            unofficial_transcripts = unofficial_qs.exclude(transcript_request__id__in=official_ids)
        except Exception:
            unofficial_transcripts = unofficial_qs

    context = {
        'staff_role': role,
        'accounts_pending': accounts_pending,
        'accounts_processed': accounts_processed,
        'accounts_rejected': accounts_rejected,
        'accounts_forwarded': accounts_forwarded,
        'exams_queue': exams_queue,
        'exams_processed': exams_processed,
        'registrar_pending': registrar_pending,
        'registrar_disapproved': registrar_disapproved,
        'official_transcripts': official_transcripts,
        'unofficial_transcripts': unofficial_transcripts,
    }

    return render(request, "staff/staff_dashboard.html", context)



@login_required
@staff_member_required
def registrar_reapprove(request, request_id):
    transcript_request = get_object_or_404(TranscriptRequest, id=request_id)

    TranscriptStatus.objects.create(
        transcript_request=transcript_request,
        stage='approved',
        remarks='Re-approved by Registrar after disapproval review.',
        updated_by=request.user.get_full_name() or request.user.username
    )

    messages.success(request, f"Transcript request for {transcript_request.student.name} has been re-approved.")
    return redirect('staff_dashboard')


@login_required
def generate_transcript(request, pk):
    transcript_request = get_object_or_404(TranscriptRequest, pk=pk)
    existing_transcript = getattr(transcript_request, 'transcript', None)
    if request.method == 'POST':
        staff = StaffProfile.objects.filter(user=request.user, role='exams_office').first()
        if not staff:
            messages.error(request, "Only Exams Office staff can generate transcripts.")
            return redirect('staff_dashboard')
        clearance = getattr(transcript_request, 'fee_clearance', None)
        if transcript_request.transcript_type == 'official':
            if not clearance or not clearance.cleared:
                messages.error(request, "Accounts verification required before transcript generation.")
                return redirect('staff_dashboard')
        action = request.POST.get('action')
        if transcript_request.transcript_type == 'official' and action == 'forward':
            TranscriptStatus.objects.create(
                transcript_request=transcript_request,
                stage='registrar',
                updated_by=staff.user.get_full_name() or staff.user.username,
                remarks='Forwarded to Registrar for final approval.'
            )
            try:
                student = transcript_request.student
                subject = "Transcript Forwarded to Registrar"
                message_body = (
                    f"Dear {student.name},\n\n"
                    f"Your official transcript has been generated by the Exams Office and forwarded to the Registrar for final approval.\n\n"
                    f"Reference: {transcript_request.reference_code}\n\n"
                    f"You will receive another email once the Registrar completes the process.\n\n"
                    f"Best regards,\n"
                    f"Academic Records Office"
                )
                email_student(subject, message_body, student)
            except Exception as e:
                print(f"Email (forward registrar) failed: {e}")
            messages.success(request, "Forwarded to Registrar and student notified.")
            return redirect('request_detail', pk=transcript_request.id)
        # If this is an unofficial transcript, use the registrar selection and helper to build signed PDF
        if transcript_request.transcript_type == 'unofficial':
            # registrar selection (the template posts registrar_id) - required
            # Prevent changing registrar / regenerating if an unofficial transcript already exists
            if existing_transcript and existing_transcript.file and existing_transcript.registrar_signature:
                messages.error(request, 'An unofficial transcript has already been generated for this request. Registrar selection is locked.')
                return redirect('request_detail', pk=transcript_request.id)

            registrar_id = request.POST.get('registrar_id') or request.POST.get('registrar')
            registrar_obj = None
            if not registrar_id:
                messages.error(request, 'Please select a Faculty Registrar before generating an unofficial transcript.')
                return redirect('generate_transcript', pk=transcript_request.id)
            try:
                registrar_obj = FacultyRegistrar.objects.filter(id=int(registrar_id)).first()
            except Exception:
                registrar_obj = None

            try:
                # Use helper which returns (transcript_obj, pdf_bytes). Pass registrar_obj so its details appear on the PDF.
                transcript_obj, pdf_bytes = generate_unofficial_transcript_pdf(transcript_request, registrar_obj, base_url=request.build_absolute_uri('/')[:-1])
                # update metadata
                transcript_obj.generated_by = staff.user.get_full_name() or staff.user.username
                transcript_obj.date_generated = timezone.now()
                transcript_obj.save()

                # create status - unofficial transcripts are immediately approved when generated
                TranscriptStatus.objects.create(
                    transcript_request=transcript_request,
                    stage='approved',
                    updated_by=staff.user.get_full_name() or staff.user.username,
                    remarks=f'Unofficial transcript generated by Exams Office. Registrar used: {registrar_obj.name if registrar_obj else "(none)"}'
                )

                # email student with attachment
                student = transcript_request.student
                safe_name = student.name.replace(" ", "_").replace("/", "_")
                file_name = f"{safe_name}_Unofficial_Transcript.pdf"
                try:
                    email_student("Your Unofficial Transcript", f"Dear {student.name},\n\nYour unofficial transcript has been generated by the Exams Office. Please find the attached PDF.\n\nReference: {transcript_request.reference_code}\n\nBest regards,\nAcademic Records Office", student, attachment=(file_name, pdf_bytes, 'application/pdf'))
                except Exception as e:
                    print(f"Failed to email unofficial transcript: {e}")

                # Send copy to registrar for records
                try:
                    from django.core.mail import send_mail
                    registrar_staff = StaffProfile.objects.filter(role='registrar').select_related('user')
                    registrar_emails = [staff.user.email for staff in registrar_staff if staff.user.email]
                    
                    if registrar_emails:
                        subject = f"Unofficial Transcript Generated - {transcript_request.reference_code}"
                        message = (
                            f"Unofficial Transcript Generated\n\n"
                            f"Student: {student.name}\n"
                            f"Index Number: {student.index_number}\n"
                            f"Reference Code: {transcript_request.reference_code}\n"
                            f"Generated By: {staff.user.get_full_name() or staff.user.username}\n"
                            f"Date: {timezone.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                            f"This is for your records. The transcript has been sent directly to the student.\n\n"
                            f"Best regards,\n"
                            f"Exams Office"
                        )
                        
                        send_mail(
                            subject,
                            message,
                            settings.DEFAULT_FROM_EMAIL,
                            registrar_emails,
                            fail_silently=True,
                        )
                except Exception as e:
                    print(f"Failed to notify registrar: {e}")

                # return generated PDF for download
                return FileResponse(BytesIO(pdf_bytes), as_attachment=True, filename=file_name)
            except Exception as e:
                print(f"Unofficial transcript generation failed: {e}")
                messages.error(request, "Failed to generate unofficial transcript. See server logs.")
                return redirect('request_detail', pk=transcript_request.id)

        # Otherwise, fall back to the existing official transcript generation flow
        # This handles official transcripts that are generated but not forwarded to registrar
        try:
            from .utils import generate_official_transcript_pdf
            transcript_obj, pdf_bytes = generate_official_transcript_pdf(transcript_request, include_registrar=False, include_vc=False, base_url=request.build_absolute_uri('/')[:-1])
            
            # Update metadata
            transcript_obj.generated_by = staff.user.get_full_name() or staff.user.username
            transcript_obj.date_generated = timezone.now()
            transcript_obj.save()

            # Create status
            TranscriptStatus.objects.create(
                transcript_request=transcript_request,
                stage='exams_office',
                updated_by=staff.user.get_full_name() or staff.user.username,
                remarks='Official transcript generated by Exams Office. Ready for registrar review.'
            )

            # Email student
            student = transcript_request.student
            safe_name = student.name.replace(" ", "_").replace("/", "_")
            file_name = f"{safe_name}_Official_Transcript_Draft.pdf"
            try:
                email_student(
                    "Official Transcript Generated - Draft",
                    f"Dear {student.name},\n\n"
                    f"Your official transcript has been generated by the Exams Office. "
                    f"This is a draft version and will be forwarded to the Registrar for final approval.\n\n"
                    f"Reference: {transcript_request.reference_code}\n\n"
                    f"You will receive another email once the Registrar completes the approval process.\n\n"
                    f"Best regards,\n"
                    f"Academic Records Office",
                    student,
                    attachment=(file_name, pdf_bytes, 'application/pdf')
                )
            except Exception as e:
                print(f"Failed to email official transcript draft: {e}")

            # Send copy to registrar for records
            try:
                from django.core.mail import send_mail
                registrar_staff = StaffProfile.objects.filter(role='registrar').select_related('user')
                registrar_emails = [staff.user.email for staff in registrar_staff if staff.user.email]
                
                if registrar_emails:
                    subject = f"Official Transcript Generated - {transcript_request.reference_code}"
                    message = (
                        f"Official Transcript Generated\n\n"
                        f"Student: {student.name}\n"
                        f"Index Number: {student.index_number}\n"
                        f"Reference Code: {transcript_request.reference_code}\n"
                        f"Generated By: {staff.user.get_full_name() or staff.user.username}\n"
                        f"Date: {timezone.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                        f"This transcript is ready for your review and approval. "
                        f"A draft has been sent to the student for their records.\n\n"
                        f"Best regards,\n"
                        f"Exams Office"
                    )
                    
                    send_mail(
                        subject,
                        message,
                        settings.DEFAULT_FROM_EMAIL,
                        registrar_emails,
                        fail_silently=True,
                    )
            except Exception as e:
                print(f"Failed to notify registrar: {e}")

            messages.success(request, "Official transcript generated and notifications sent.")
            return redirect('request_detail', pk=transcript_request.id)
            
        except Exception as e:
            print(f"Official transcript generation failed: {e}")
            messages.error(request, "Failed to generate official transcript. See server logs.")
            return redirect('request_detail', pk=transcript_request.id)

        # Fallback to simple PDF generation if utils function fails
        buffer = BytesIO()
        p = canvas.Canvas(buffer, pagesize=A4)
        width, height = A4

        p.setFont("Helvetica-Bold", 18)
        p.drawCentredString(width / 2, height - 80, "OFFICIAL TRANSCRIPT")
    # include available faculty registrars for the template (used for unofficial flow)
    registrars = FacultyRegistrar.objects.all()
    parsed_registrar_id = None
    try:
        st = transcript_request.statuses.filter(stage='exams_office').first()
        if st and st.remarks:
            import re
            m = re.search(r'Registrar used:\s*(.+)', st.remarks)
            if m:
                reg_name = m.group(1).strip()
                r = FacultyRegistrar.objects.filter(name__iexact=reg_name).first()
                if r:
                    parsed_registrar_id = r.id
    except Exception:
        parsed_registrar_id = None

    return render(request, "generate_transcript.html", {
        'transcript_request': transcript_request,
        'registrars': registrars,
        'parsed_registrar_id': parsed_registrar_id,
    })


@login_required
def student_download_transcript(request, pk):
    transcript_request = get_object_or_404(TranscriptRequest, pk=pk)
    student_profile = StudentProfile.objects.filter(user=request.user).first()
    if student_profile and student_profile.student == transcript_request.student:
        pass  
    else:
        staff_profile = StaffProfile.objects.filter(user=request.user).first()
        if not staff_profile:
            messages.error(request, "You are not authorized to access this transcript.")
            return redirect('student_dashboard')

    transcript_type = transcript_request.transcript_type.lower()

    if transcript_type == 'official':
        is_approved = transcript_request.statuses.filter(stage__in=['registrar', 'approved']).exists()
    else:
        is_approved = transcript_request.statuses.filter(stage__in=['exams_office', 'approved']).exists()

    if not is_approved:
        messages.error(request, "This transcript is not approved yet.")
        return redirect('student_dashboard')

    transcript = Transcript.objects.filter(transcript_request=transcript_request, file__isnull=False).first()
    if transcript and transcript.file:
        try:
            file_path = transcript.file.path
            filename = f"{transcript_request.reference_code}_{transcript_request.get_transcript_type_display()}.pdf"
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=filename)
        except Exception:
            messages.error(request, "Unable to retrieve transcript file.")
            return redirect('student_dashboard')

    buffer = BytesIO()
    p = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    student = transcript_request.student

    p.setFont("Helvetica-Bold", 18)
    p.drawCentredString(width / 2, height - 80, f"{transcript_request.get_transcript_type_display().upper()} TRANSCRIPT")

    y = height - 140
    details = [
        f"Name: {student.name}",
        f"Index Number: {student.index_number}",
        f"Program: {student.program.name}",
        f"Department: {student.department.department}",
        f"Transcript Type: {transcript_request.get_transcript_type_display()}",
        f"Reference Code: {transcript_request.reference_code}",
        f"Date Requested: {transcript_request.date_requested.strftime('%Y-%m-%d %H:%M')}",
    ]
    for line in details:
        p.drawString(100, y, line)
        y -= 20

    p.showPage()
    p.save()
    buffer.seek(0)

    filename = f"{transcript_request.reference_code}_{transcript_request.get_transcript_type_display()}.pdf"
    return FileResponse(buffer, as_attachment=True, filename=filename)


def verify_transcript(request, code):
    code_decoded = urllib.parse.unquote(code)
    import re
    def clean_ref(r):
        return re.sub(r'(?i)^ref[-_]?','', (r or '') )

    tr = None
    # Case A: code contains separator like '|' or '~' (legacy)
    if '|' in code_decoded or '~' in code_decoded:
        sep = '|' if '|' in code_decoded else '~'
        part1, part2 = code_decoded.split(sep, 1)
        candidates = [(part1, part2), (part2, part1)]
        for a, b in candidates:
            ref_try = clean_ref(a)
            idx_try = b
            tr = TranscriptRequest.objects.select_related('student', 'student__program', 'student__department').filter(
                reference_code__icontains=ref_try, student__index_number=idx_try
            ).first()
            if tr:
                break
    else:
        # Case B: concatenated index+ref (no separator) — try reasonable splits
        s = code_decoded.strip()
        # We attempt to split at plausible boundaries: index numbers are often numeric and of known length (e.g., 7-10)
        # We'll try splits where left part length is between 5 and 12 characters.
        for left_len in range(5, min(13, len(s))):
            left = s[:left_len]
            right = s[left_len:]
            ref_try = clean_ref(right)
            idx_try = left
            tr = TranscriptRequest.objects.select_related('student', 'student__program', 'student__department').filter(
                reference_code__icontains=ref_try, student__index_number=idx_try
            ).first()
            if tr:
                break
    if not tr:
        return render(request, 'verify_result.html', {
            'valid': False,
            'message': 'No matching transcript request found for the provided code.'
        })

    approved = tr.statuses.filter(stage='approved').exists()
    return render(request, 'verify_result.html', {
        'valid': approved,
        'transcript_request': tr,
        'message': 'Verified and approved.' if approved else 'Record found but not approved/dispatched yet.'
    })


@login_required
def download_invoice(request, pk):
    tr = get_object_or_404(TranscriptRequest, pk=pk)
    profile = StudentProfile.objects.select_related('student').filter(user=request.user).first()
    if not profile or profile.student != tr.student:
        messages.error(request, "You are not authorized to download this invoice.")
        return redirect('student_dashboard')

    clearance = getattr(tr, 'fee_clearance', None)
    if not clearance or not clearance.invoice_file:
        messages.error(request, "No invoice file attached for this request.")
        return redirect('student_dashboard')

    try:
        file_path = clearance.invoice_file.path
        return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=file_path.split('/')[-1])
    except Exception as e:
        messages.error(request, "Unable to retrieve invoice file.")
        return redirect('student_dashboard')



def parse_date(date_value):
    if not date_value:
        return None
    try:
        if isinstance(date_value, datetime):
            return date_value.date()
        return datetime.strptime(str(date_value), "%Y-%m-%d").date()
    except ValueError:
        try:
            return datetime.strptime(str(date_value), "%m/%d/%Y").date()
        except ValueError:
            raise ValueError(f"Invalid date format: {date_value}. Expected YYYY-MM-DD or MM/DD/YYYY.")


@login_required
def upload_students(request):
    upload_form = StudentUploadForm()
    student_form = StudentForm()
    uploaded_count = 0
    errors = []

    if request.method == "POST":
        if "file_upload" in request.POST:
            upload_form = StudentUploadForm(request.POST, request.FILES)
            if upload_form.is_valid():
                file = request.FILES["file"]

                if file.name.endswith(".csv"):
                    data = TextIOWrapper(file.file, encoding="utf-8")
                    reader = csv.DictReader(data)
                    for i, row in enumerate(reader, start=2):
                        try:
                            index_number = str(row.get("index_number", "")).strip()
                            name = str(row.get("name", "")).strip()
                            program_name = str(row.get("program_name", "")).strip()
                            department_name = str(row.get("department_name", "")).strip()
                            owes_fees_raw = row.get("owes_fees", "")

                            if not index_number or not name:
                                raise ValueError("Missing required 'index_number' or 'name'.")

                            department, _ = Department.objects.get_or_create(
                                department=department_name or "General"
                            )
                            program, _ = Program.objects.get_or_create(
                                name=program_name or "General Program",
                                department=department
                            )

                            date_entered = parse_date(str(row.get("date_entered", "")).strip()) or None
                            date_completed = parse_date(str(row.get("date_completed", "")).strip()) or None

                            Student.objects.update_or_create(
                                index_number=index_number,
                                defaults={
                                    "name": name,
                                    "date_entered": date_entered,
                                    "date_completed": date_completed,
                                    "program": program,
                                    "department": department,
                                    "owes_fees": str(owes_fees_raw).strip().upper() in ["YES", "TRUE", "1"],
                                },
                            )
                            uploaded_count += 1

                        except Exception as e:
                            errors.append(f"Row {i}: {e}")

                elif file.name.endswith((".xlsx", ".xls")):
                    wb = openpyxl.load_workbook(file)
                    sheet = wb.active
                    for i, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
                        try:
                            name, index_number, date_entered_raw, date_completed_raw, program_name, department_name, owes_fees = row

                            index_number = str(index_number).strip()
                            name = str(name).strip()
                            program_name = str(program_name or "").strip()
                            department_name = str(department_name or "").strip()

                            if not index_number or not name:
                                raise ValueError("Missing required 'index_number' or 'name'.")

                            department, _ = Department.objects.get_or_create(
                                department=department_name or "General"
                            )
                            program, _ = Program.objects.get_or_create(
                                name=program_name or "General Program",
                                department=department
                            )

                            date_entered = parse_date(str(date_entered_raw).strip()) or None
                            date_completed = parse_date(str(date_completed_raw).strip()) or None

                        
                            Student.objects.update_or_create(
                                index_number=index_number,
                                defaults={
                                    "name": name,
                                    "date_entered": date_entered,
                                    "date_completed": date_completed,
                                    "program": program,
                                    "department": department,
                                    "owes_fees": str(owes_fees or "").strip().upper() in ["YES", "TRUE", "1"],
                                },
                            )
                            uploaded_count += 1

                        except Exception as e:
                            errors.append(f"Row {i}: {e}")
                else:
                    messages.error(request, "Please upload a valid CSV or Excel file.")
                    return redirect("upload_students")

                # Final messages
                if uploaded_count:
                    messages.success(request, f"{uploaded_count} students uploaded successfully!")
                if errors:
                    # keep HTML safe if your template renders messages as safe; otherwise consider storing in logs
                    messages.warning(request, f"Some rows failed:<br>{'<br>'.join(errors)}")
                return redirect("upload_students")

        # MANUAL ADD
        elif "manual_add" in request.POST:
            student_form = StudentForm(request.POST)
            if student_form.is_valid():
                student_form.save()
                messages.success(request, "Student added successfully!")
                return redirect("upload_students")
            else:
                messages.error(request, "Please correct the errors in the manual entry form.")

    context = {
        "upload_form": upload_form,
        "student_form": student_form,
    }
    return render(request, "upload_students.html", context)



def manage_students(request):
    return render(request, 'manage_students.html')


@csrf_exempt
def momo_callback(request):
    if request.method != 'POST':
        return HttpResponseNotFound('Not found')

    try:
        raw = request.body
        signature = request.headers.get('X-Signature', '')
        if not settings.DEBUG:
            secret = settings.MOMO_WEBHOOK_SECRET.encode('utf-8')
            expected = hmac.new(secret, raw, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, expected):
                return HttpResponseNotFound('Invalid signature')

        payload = json.loads(raw.decode('utf-8'))
        reference = payload.get('reference')
        original_reference = payload.get('original_reference') or reference
        status_ok = str(payload.get('status')).lower() == 'success'
        amount_paid = payload.get('amount')

        tr = TranscriptRequest.objects.select_related('student').filter(reference_code=original_reference).first()
        if not tr:
            return HttpResponseNotFound('Unknown reference')

        if status_ok:
            tr.payment_made = True
            tr.save(update_fields=['payment_made'])

            TranscriptStatus.objects.create(
                transcript_request=tr,
                stage='accounts_office',
                updated_by='System Auto',
                remarks=f"Payment received via Paystack. Amount: GHS {amount_paid}. Ref: {reference}. Time: {timezone.now().strftime('%Y-%m-%d %H:%M:%S')}"
            )
        return render(request, 'verify_result.html', {
            'valid': status_ok,
            'message': 'Payment processed successfully.' if status_ok else 'Payment failed.'
        })
    except Exception as e:
        return render(request, 'verify_result.html', {'valid': False, 'message': f'Error: {e}'})



@login_required
def student_approved_transcripts(request):
    profile = StudentProfile.objects.select_related('student').filter(user=request.user).first()
    if not profile or not profile.student:
        messages.error(request, "No student record found for your account.")
        return redirect('student_dashboard')

    student = profile.student
    approved_reqs_q = (
        Q(transcript__approval__approved=True)
        | Q(selections__batch__status='approved')
        | Q(statuses__stage='approved')
    )

    approved_requests = TranscriptRequest.objects.filter(
        student=student
    ).filter(approved_reqs_q).distinct().order_by('-date_requested')

    # Build a list of items (request + optional transcript + computed approved date)
    approved_items = []
    for req in approved_requests:
        transcript = getattr(req, 'transcript', None)
        # Prefer transcript.date_generated for approved date, fall back to the approved status timestamp
        approved_date = None
        if transcript and transcript.date_generated:
            approved_date = transcript.date_generated
        else:
            st = req.statuses.filter(stage='approved').first()
            approved_date = st.updated_on if st else None

        approved_items.append({
            'request': req,
            'transcript': transcript,
            'approved_date': approved_date,
        })

    return render(request, 'student_approved_transcripts.html', {
        'approved_transcripts': approved_items,
        'student': student,
    })

@login_required
def download_transcript(request, pk):
    """Allow student to download their approved transcript PDF"""
    transcript_request = get_object_or_404(
        TranscriptRequest,
        pk=pk,
        student__user=request.user
    )

    transcript = Transcript.objects.filter(transcript_request=transcript_request).first()
    if not transcript or not transcript.file:
        messages.error(request, "Transcript file not available for download.")
        return redirect('student_approved_transcripts')

    # Serve the PDF file
    file_path = transcript.file.path
    with open(file_path, 'rb') as f:
        response = HttpResponse(f.read(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{transcript.transcript_request.reference_code}.pdf"'
        return response

@login_required
def notify_payment_made(request, pk):
    """Student notifies accounts office that they have made a bank payment"""
    tr = get_object_or_404(TranscriptRequest, pk=pk)
    profile = StudentProfile.objects.select_related('student').filter(user=request.user).first()
    
    if not profile or profile.student != tr.student:
        messages.error(request, "You are not authorized for this action.")
        return redirect('student_dashboard')

    clearance = getattr(tr, 'fee_clearance', None)
    if not clearance or not clearance.owes:
        messages.error(request, "No outstanding payment found for this request.")
        return redirect('student_dashboard')

    if request.method == 'POST':
        tr.payment_made = True
        tr.save(update_fields=['payment_made'])

        TranscriptStatus.objects.create(
            transcript_request=tr,
            stage='accounts_office',
            updated_by=f"Student: {profile.student.name}",
            remarks=f"Student notified that bank payment has been made. Amount: GHS {clearance.amount_owed}. Awaiting accounts office verification."
        )

        try:
            from django.core.mail import send_mail
            from django.conf import settings
            
            accounts_staff = StaffProfile.objects.filter(role='accounts_office').select_related('user')
            accounts_emails = [staff.user.email for staff in accounts_staff if staff.user.email]
            
            if accounts_emails:
                subject = f"Payment Notification - {tr.reference_code}"
                message = (
                    f"Student Payment Notification\n\n"
                    f"Student: {profile.student.name}\n"
                    f"Index Number: {profile.student.index_number}\n"
                    f"Reference Code: {tr.reference_code}\n"
                    f"Amount Paid: GHS {clearance.amount_owed}\n"
                    f"Payment Method: Bank Transfer\n"
                    f"Notification Time: {timezone.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                    f"Please verify this payment and update the student's request status.\n\n"
                    f"Best regards,\n"
                    f"Transcript Management System"
                )
                
                send_mail(
                    subject,
                    message,
                    settings.DEFAULT_FROM_EMAIL,
                    accounts_emails,
                    fail_silently=True,
                )
        except Exception as e:
            print(f"Failed to send email notification to accounts office: {e}")

        messages.success(request, "Payment notification sent to Accounts Office. They will verify your payment and update your request status.")
        return redirect('student_dashboard')

    return render(request, 'notify_payment.html', {
        'transcript_request': tr,
        'amount_owed': clearance.amount_owed,
    })


@login_required
@staff_member_required
def accounts_verification_queue(request):
    if not request.user.is_staff:
        return redirect('login')
    staff = StaffProfile.objects.filter(user=request.user, role='accounts_office').first()
    if not staff:
        messages.error(request, 'Only Accounts Office staff can access this page.')
        return redirect('staff_dashboard')
    # Include requests where students have made payment but haven't been cleared yet
    items = TranscriptRequest.objects.filter(
        payment_made=True
    ).exclude(
        fee_clearance__cleared=True
    ).select_related('student').order_by('-date_requested')
    return render(request, 'accounts_verification_queue.html', { 'items': items })


@login_required
@staff_member_required
def accounts_verify_request(request, pk):
    if not request.user.is_staff:
        return redirect('login')
    staff = StaffProfile.objects.filter(user=request.user, role='accounts_office').first()
    if not staff:
        messages.error(request, 'Only Accounts Office staff can verify payments.')
        return redirect('staff_dashboard')
    tr = get_object_or_404(TranscriptRequest, pk=pk)
    FeeClearance.objects.update_or_create(
        transcript_request=tr,
        defaults={
            'cleared': True,
            'owes': False,
            'amount_owed': 0,
            'remarks': 'Cleared after payment verification by Accounts.',
            'officer_name': request.user.get_full_name() or request.user.username,
        }
    )
    TranscriptStatus.objects.create(
        transcript_request=tr,
        stage='accounts_office',
        updated_by=request.user.get_full_name() or request.user.username,
        remarks='Payment verified and cleared.'
    )
    TranscriptStatus.objects.create(
        transcript_request=tr,
        stage='exams_office',
        updated_by='System Auto',
        remarks='Forwarded to Exams Office for transcript generation.'
    )
    try:
        student = tr.student
        subject = "Transcript Payment Verified"
        message_body = (
            f"Dear {student.name},\n\n"
            f"Your payment has been verified by the Accounts Office. "
            f"Your dashboard has been updated and your request has been forwarded to the Exams Office for processing.\n\n"
            f"Reference: {tr.reference_code}\n\n"
            f"Best regards,\n"
            f"Academic Records Office"
        )

        # Prefer the email_student helper which resolves StudentProfile and user emails
        try:
            email_sent = False
            try:
                from .views import email_student
            except Exception:
                email_student = globals().get('email_student')

            if callable(email_student):
                try:
                    email_sent = bool(email_student(subject, message_body, student))
                except Exception:
                    email_sent = False

            # Fallback: resolve direct recipient and use safe_send_mail
            if not email_sent:
                recipient = None
                try:
                    recipient = getattr(getattr(student, 'user', None), 'email', None)
                except Exception:
                    recipient = None

                if not recipient:
                    try:
                        sp = StudentProfile.objects.select_related('user').filter(student=student).first()
                        if sp and getattr(sp.user, 'email', None):
                            recipient = sp.user.email
                    except Exception:
                        recipient = None

                if recipient:
                    safe_send_mail(subject, message_body, recipient)

        except Exception as e:
            print(f"Email notify (queue verify) failed: {e}")
    except Exception as e:
        print(f"Email notify (queue verify) outer failed: {e}")
    messages.success(request, 'Payment verified and forwarded to Exams Office.')
    return redirect('accounts_verification_queue')




