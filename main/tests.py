from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse
from unittest.mock import patch

from .models import AnimationVideo, AuditLog, Category, Flipbook


class AuditLogTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.category = Category.objects.create(name='Mathematics')
        self.staff_user = User.objects.create_user(
            username='admin',
            password='secret123',
            is_staff=True,
        )

    @patch('main.views.verify_recaptcha', return_value=True)
    def test_register_creates_audit_log(self, mock_recaptcha):
        response = self.client.post(
            reverse('register'),
            {
                'first_name': 'Test',
                'no_middle_name': '1',
                'last_name': 'User',
                'email': 'test@gmail.com',
                'username': 'tester',
                'lrn_number': '123456789012',
                'grade_level': 'Grade 1',
                'section': '1',
                'password1': 'strong_pass123',
                'password2': 'strong_pass123',
            },
        )

        self.assertRedirects(response, reverse('login'))
        self.assertTrue(AuditLog.objects.filter(action='register', target_label='tester').exists())

    @patch('main.views.verify_recaptcha', return_value=True)
    def test_register_exceeds_max_password_length(self, mock_recaptcha):
        response = self.client.post(
            reverse('register'),
            {
                'first_name': 'Test',
                'no_middle_name': '1',
                'last_name': 'User',
                'email': 'testmax@gmail.com',
                'username': 'testermax',
                'lrn_number': '123456789019',
                'grade_level': 'Grade 1',
                'section': '1',
                'password1': 'a_very_long_password15_chars_exceeded',
                'password2': 'a_very_long_password15_chars_exceeded',
            },
        )
        self.assertEqual(response.status_code, 200)
        messages = list(response.context['messages'])
        self.assertTrue(any('15 characters' in str(m) for m in messages))

    def test_video_create_creates_audit_log(self):
        self.client.force_login(self.staff_user)

        response = self.client.post(
            reverse('video_create'),
            {
                'title': 'Counting Song',
                'description': 'Fun counting video',
                'category': self.category.pk,
                'craft_category': 'Toys & Games',
                'grade': 'Grade 1',
            },
        )

        if response.status_code == 200:
            print("Form errors:", response.context['form'].errors)

        self.assertRedirects(response, '/dashboard/#section-videos')
        video = AnimationVideo.objects.get(title='Counting Song')
        self.assertTrue(AuditLog.objects.filter(action='create', target_id=video.pk).exists())

    @patch('main.views.verify_recaptcha', return_value=True)
    def test_register_sends_email(self, mock_recaptcha):
        from django.core import mail
        mail.outbox = []
        
        response = self.client.post(
            reverse('register'),
            {
                'first_name': 'Student',
                'no_middle_name': '1',
                'last_name': 'Test',
                'email': 'student@gmail.com',
                'username': 'student_test',
                'lrn_number': '987654321012',
                'grade_level': 'Grade 1',
                'section': '1',
                'password1': 'strong_pass123',
                'password2': 'strong_pass123',
            },
        )
        self.assertRedirects(response, reverse('login'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Registration Submitted", mail.outbox[0].subject)
        self.assertIn("student@gmail.com", mail.outbox[0].to)
        
    @patch('main.views.verify_recaptcha', return_value=True)
    def test_teacher_register_sends_email(self, mock_recaptcha):
        from django.core import mail
        mail.outbox = []
        
        response = self.client.post(
            reverse('teacher_register'),
            {
                'first_name': 'Teacher',
                'no_middle_name': '1',
                'last_name': 'Test',
                'email': 'teacher@gmail.com',
                'username': 'teacher_test',
                'password1': 'strong_pass123',
                'password2': 'strong_pass123',
            },
        )
        self.assertRedirects(response, reverse('login'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Registration Submitted", mail.outbox[0].subject)
        self.assertIn("teacher@gmail.com", mail.outbox[0].to)

    @patch('main.views.verify_recaptcha', return_value=True)
    def test_register_without_middle_name_fails(self, mock_recaptcha):
        response = self.client.post(
            reverse('register'),
            {
                'first_name': 'NoMiddle',
                'last_name': 'User',
                'email': 'nomiddle@gmail.com',
                'username': 'nomiddle_user',
                'lrn_number': '111122223333',
                'grade_level': 'Grade 1',
                'section': '1',
                'password1': 'strong_pass123',
                'password2': 'strong_pass123',
            },
        )
        self.assertEqual(response.status_code, 200)
        messages = list(response.context['messages'])
        self.assertTrue(any('Middle Name' in str(m) for m in messages))

    @patch('main.views.verify_recaptcha', return_value=True)
    def test_register_with_suffix_and_middle_name(self, mock_recaptcha):
        response = self.client.post(
            reverse('register'),
            {
                'first_name': 'Juan',
                'middle_name': 'Santos',
                'suffix': 'Jr.',
                'last_name': 'Dela Cruz',
                'email': 'juandelacruz@gmail.com',
                'username': 'juan_jr',
                'lrn_number': '555566667777',
                'grade_level': 'Grade 1',
                'section': '1',
                'password1': 'strong_pass123',
                'password2': 'strong_pass123',
            },
        )
        self.assertRedirects(response, reverse('login'))
        user = User.objects.get(username='juan_jr')
        self.assertEqual(user.profile.middle_name, 'Santos')
        self.assertEqual(user.profile.suffix, 'Jr.')

    @patch('main.views.verify_recaptcha', return_value=True)
    def test_reregister_unapproved_student_succeeds(self, mock_recaptcha):
        # Initial registration request (unapproved)
        self.client.post(
            reverse('register'),
            {
                'first_name': 'Juan',
                'no_middle_name': '1',
                'last_name': 'Dela Cruz',
                'email': 'unapproved_user@gmail.com',
                'username': 'unapproved_user',
                'lrn_number': '123412341234',
                'grade_level': 'Grade 1',
                'section': '1',
                'password1': 'strong_pass123',
                'password2': 'strong_pass123',
            },
        )
        user1 = User.objects.get(username='unapproved_user')
        self.assertFalse(user1.profile.is_approved)

        # Re-registering with same email/username/LRN but updated section
        response = self.client.post(
            reverse('register'),
            {
                'first_name': 'Juan',
                'no_middle_name': '1',
                'last_name': 'Dela Cruz',
                'email': 'unapproved_user@gmail.com',
                'username': 'unapproved_user',
                'lrn_number': '123412341234',
                'grade_level': 'Grade 1',
                'section': '2',
                'password1': 'strong_pass123',
                'password2': 'strong_pass123',
            },
        )
        self.assertRedirects(response, reverse('login'))
        user2 = User.objects.get(username='unapproved_user')
        self.assertEqual(user2.profile.section, '1-2')
        self.assertFalse(user2.profile.is_approved)

    @patch('main.views.verify_recaptcha', return_value=True)
    def test_register_already_approved_email_fails(self, mock_recaptcha):
        approved_user = User.objects.create_user(
            username='approved_user',
            email='approved@gmail.com',
            password='strong_pass123'
        )
        approved_user.profile.is_approved = True
        approved_user.profile.save()

        response = self.client.post(
            reverse('register'),
            {
                'first_name': 'New',
                'no_middle_name': '1',
                'last_name': 'User',
                'email': 'approved@gmail.com',
                'username': 'new_user',
                'lrn_number': '999988887777',
                'grade_level': 'Grade 1',
                'section': '1',
                'password1': 'strong_pass123',
                'password2': 'strong_pass123',
            },
        )
        self.assertEqual(response.status_code, 200)
        messages = list(response.context['messages'])
        self.assertTrue(any('already registered' in str(m) for m in messages))

    @patch('main.views.verify_recaptcha', return_value=True)
    def test_register_student_named_section(self, mock_recaptcha):
        response = self.client.post(
            reverse('register'),
            {
                'first_name': 'Maria',
                'no_middle_name': '1',
                'last_name': 'Santos',
                'email': 'maria_santos@gmail.com',
                'username': 'mariasantos',
                'lrn_number': '112233445566',
                'grade_level': 'Grade 3',
                'section': 'SMART',
                'password1': 'strong_pass123',
                'password2': 'strong_pass123',
            },
        )
        self.assertRedirects(response, reverse('login'))
        student = User.objects.get(username='mariasantos')
        self.assertEqual(student.profile.grade_level, 'Grade 3')
        self.assertEqual(student.profile.section, 'SMART')
        self.assertFalse(student.profile.is_approved)

    def test_student_cannot_change_grade_or_section_via_profile(self):
        student = User.objects.create_user(
            username='student_no_change',
            email='student_no_change@gmail.com',
            password='strong_pass123'
        )
        student.profile.is_approved = True
        student.profile.role = 'CLIENT'
        student.profile.grade_level = 'Grade 3'
        student.profile.section = 'SMART'
        student.profile.save()

        self.client.force_login(student)
        get_response = self.client.get(reverse('edit_profile'))
        self.assertEqual(get_response.status_code, 200)
        self.assertContains(get_response, 'id="id_grade_level_display"')
        self.assertContains(get_response, 'value="Grade 3" readonly disabled')
        self.assertContains(get_response, 'id="id_section_display"')
        self.assertContains(get_response, 'value="SMART" readonly disabled')

        response = self.client.post(
            reverse('edit_profile'),
            {
                'username': 'student_no_change_updated',
                'grade_level': 'Grade 4',
                'section': 'RESILIENCE',
            }
        )
        self.assertRedirects(response, reverse('edit_profile'))
        student.refresh_from_db()
        student.profile.refresh_from_db()
        self.assertEqual(student.username, 'student_no_change_updated')
        self.assertEqual(student.profile.grade_level, 'Grade 3')
        self.assertEqual(student.profile.section, 'SMART')
        self.assertIsNone(student.profile.pending_grade)
        self.assertIsNone(student.profile.pending_section)

    def test_approve_user_sends_email(self):
        from django.core import mail
        mail.outbox = []
        
        pending_user = User.objects.create_user(
            username='pending_student',
            email='pending_student@gmail.com',
            password='strong_pass123'
        )
        pending_user.profile.is_approved = False
        pending_user.profile.save()
        
        super_admin = User.objects.create_superuser(
            username='superadmin',
            password='super_password123',
            email='super@gmail.com'
        )
        super_admin.profile.role = 'SUPER_ADMIN'
        super_admin.profile.save()
        self.client.force_login(super_admin)
        
        response = self.client.post(
            reverse('approve_user', kwargs={'pk': pending_user.pk}),
            {}
        )
        self.assertRedirects(response, '/dashboard/#section-pending')
        
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Account Approved", mail.outbox[0].subject)
        self.assertIn("pending_student@gmail.com", mail.outbox[0].to)


class BulkApprovalTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.super_admin = User.objects.create_superuser(
            username='superadmin',
            password='super_password123',
            email='super@gmail.com'
        )
        self.super_admin.profile.role = 'SUPER_ADMIN'
        self.super_admin.profile.save()
        
        self.teacher_user = User.objects.create_user(
            username='teacher',
            password='teacher_password123',
            email='teacher@gmail.com'
        )
        self.teacher_user.profile.role = 'TEACHER'
        self.teacher_user.profile.save()

        # Create some pending student users
        self.pending_student1 = User.objects.create_user(
            username='pending1',
            email='pending1@gmail.com',
            password='strong_pass123'
        )
        self.pending_student1.profile.is_approved = False
        self.pending_student1.profile.grade_level = 'Grade 1'
        self.pending_student1.profile.save()

        self.pending_student2 = User.objects.create_user(
            username='pending2',
            email='pending2@gmail.com',
            password='strong_pass123'
        )
        self.pending_student2.profile.is_approved = False
        self.pending_student2.profile.grade_level = 'Grade 2'
        self.pending_student2.profile.save()

    def test_bulk_approve_users(self):
        self.client.force_login(self.super_admin)
        import json
        response = self.client.post(
            reverse('bulk_approval_action'),
            data=json.dumps({
                'action': 'approve',
                'model_type': 'user',
                'ids': [self.pending_student1.pk, self.pending_student2.pk]
            }),
            content_type='application/json'
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'success')
        self.assertIn('Successfully approved 2 item(s)', data['message'])
        
        # Verify both are approved now
        self.pending_student1.refresh_from_db()
        self.pending_student2.refresh_from_db()
        self.assertTrue(self.pending_student1.profile.is_approved)
        self.assertTrue(self.pending_student2.profile.is_approved)

    def test_bulk_deny_users(self):
        self.client.force_login(self.super_admin)
        import json
        response = self.client.post(
            reverse('bulk_approval_action'),
            data=json.dumps({
                'action': 'deny',
                'model_type': 'user',
                'ids': [self.pending_student1.pk, self.pending_student2.pk]
            }),
            content_type='application/json'
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'success')
        self.assertIn('Successfully denied 2 item(s)', data['message'])

        # Verify they are archived/inactive
        self.pending_student1.refresh_from_db()
        self.pending_student2.refresh_from_db()
        self.assertFalse(self.pending_student1.is_active)
        self.assertFalse(self.pending_student2.is_active)
        self.assertTrue(self.pending_student1.profile.is_archived)
        self.assertTrue(self.pending_student2.profile.is_archived)

    def test_bulk_approval_unauthorized(self):
        # Teacher is not a super admin, should be rejected/redirected
        self.client.force_login(self.teacher_user)
        import json
        response = self.client.post(
            reverse('bulk_approval_action'),
            data=json.dumps({
                'action': 'approve',
                'model_type': 'user',
                'ids': [self.pending_student1.pk]
            }),
            content_type='application/json'
        )
        # Should redirect to home or login because user_passes_test(is_super_admin) redirects by default
        self.assertEqual(response.status_code, 302)


class NotificationTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username='registered_student',
            email='registered@gmail.com',
            password='password123'
        )
        self.user.profile.is_approved = True
        self.user.profile.save()

    def test_new_user_sees_welcome_notification(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('notifications'))
        self.assertEqual(response.status_code, 200)
        notifs = response.context['notifications']
        self.assertEqual(len(notifs), 1)
        self.assertIn("Welcome to CraftyKids", notifs[0].title)

    def test_old_notifications_expire_after_seven_days(self):
        from datetime import timedelta
        from django.utils.timezone import now
        from main.models import Notification

        # Create an old notification 10 days ago
        old_notif = Notification.objects.create(
            title="Old Announcement",
            message="This is old news.",
            created_at=now() - timedelta(days=10)
        )
        Notification.objects.filter(pk=old_notif.pk).update(created_at=now() - timedelta(days=10))

        self.client.force_login(self.user)
        response = self.client.get(reverse('notifications'))
        self.assertEqual(response.status_code, 200)
        notifs = list(response.context['notifications'])
        titles = [n.title for n in notifs]
        self.assertNotIn("Old Announcement", titles)


class FlipbookQuizTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.category = Category.objects.create(name='Mathematics')
        self.teacher_user = User.objects.create_user(
            username='teacher_quiz',
            password='password123',
            email='teacher_quiz@gmail.com'
        )
        self.teacher_user.profile.role = 'TEACHER'
        self.teacher_user.profile.is_approved = True
        self.teacher_user.profile.save()

        self.student_user = User.objects.create_user(
            username='student_quiz',
            password='password123',
            email='student_quiz@gmail.com'
        )
        self.student_user.profile.role = 'CLIENT'
        self.student_user.profile.is_approved = True
        self.student_user.profile.save()

        self.flipbook = Flipbook.objects.create(
            title='Fun Math Story',
            description='Learn numbers!',
            category=self.category,
            author=self.teacher_user
        )

    def test_quiz_creation_and_question_addition(self):
        self.client.force_login(self.teacher_user)
        # GET quiz_manage view creates a FlipbookQuiz if none exists
        response = self.client.get(reverse('quiz_manage', kwargs={'pk': self.flipbook.pk}))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(hasattr(self.flipbook, 'quiz'))

        # Add a question via POST
        response = self.client.post(
            reverse('quiz_manage', kwargs={'pk': self.flipbook.pk}),
            {
                'add_question': '1',
                'question-question_text': 'What is 2 + 2?',
                'question-option_a': '4',
                'question-option_b': '3',
                'question-option_c': '5',
                'question-option_d': '2',
                'question-correct_option': 'A',
                'question-order': 1
            }
        )
        self.assertRedirects(response, reverse('quiz_manage', kwargs={'pk': self.flipbook.pk}))
        self.assertEqual(self.flipbook.quiz.questions.count(), 1)
        question = self.flipbook.quiz.questions.first()
        self.assertEqual(question.question_text, 'What is 2 + 2?')
        self.assertEqual(question.correct_option, 'A')

    def test_student_quiz_submission_and_bonus_stars(self):
        from main.models import FlipbookQuiz, FlipbookQuestion, StudentQuizAttempt
        quiz = FlipbookQuiz.objects.create(flipbook=self.flipbook, pass_percentage=50)
        q1 = FlipbookQuestion.objects.create(
            quiz=quiz,
            question_text='What color is the sky?',
            option_a='Blue',
            option_b='Green',
            correct_option='A',
            order=1
        )
        q2 = FlipbookQuestion.objects.create(
            quiz=quiz,
            question_text='What is 5 + 5?',
            option_a='12',
            option_b='10',
            correct_option='B',
            order=2
        )

        self.client.force_login(self.student_user)
        import json
        
        # Submit correct answers to both questions
        response = self.client.post(
            reverse('submit_flipbook_quiz'),
            data=json.dumps({
                'flipbook_id': self.flipbook.pk,
                'answers': {
                    str(q1.pk): 'A',
                    str(q2.pk): 'B'
                }
            }),
            content_type='application/json'
        )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['passed'])
        self.assertEqual(data['score'], 2)
        self.assertEqual(data['total'], 2)
        self.assertEqual(data['stars_awarded'], 30)

        # Verify StudentQuizAttempt record created
        self.assertEqual(StudentQuizAttempt.objects.filter(user=self.student_user, quiz=quiz).count(), 1)
        
        # Verify points awarded to student profile (+30)
        self.student_user.profile.refresh_from_db()
        self.assertEqual(self.student_user.profile.points, 30)

        # Retake quiz and pass again -> score should be updated, but no extra stars awarded
        response2 = self.client.post(
            reverse('submit_flipbook_quiz'),
            data=json.dumps({
                'flipbook_id': self.flipbook.pk,
                'answers': {
                    str(q1.pk): 'A',
                    str(q2.pk): 'B'
                }
            }),
            content_type='application/json'
        )
        self.assertEqual(response2.status_code, 200)
        data2 = response2.json()
        self.assertTrue(data2['passed'])
        self.assertEqual(data2['stars_awarded'], 0)
        self.student_user.profile.refresh_from_db()
        self.assertEqual(self.student_user.profile.points, 30)

    def test_flipbook_tagalog_language_toggle(self):
        self.flipbook.title_tl = "Paghuhugas ng Kamay"
        self.flipbook.description_tl = "Isang simpleng paraan upang maging malinis."
        self.flipbook.save()

        self.client.force_login(self.student_user)
        response = self.client.get(reverse('flipbook_detail', kwargs={'pk': self.flipbook.pk}) + '?lang=tl')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['current_lang'], 'tl')
        self.assertContains(response, "Paghuhugas ng Kamay")

    def test_content_ordering_newest_first(self):
        f2 = Flipbook.objects.create(
            title='Newest Story Book',
            description='Brand new content',
            category=self.category,
            author=self.teacher_user
        )
        response = self.client.get(reverse('flipbook_list'))
        self.assertEqual(response.status_code, 200)
        flipbooks = list(response.context['flipbooks'])
        self.assertEqual(flipbooks[0], f2)


class FlipbookUploadAndValidationTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name='Science')
        import io
        import pypdf

        # Create 1-page PDF
        writer1 = pypdf.PdfWriter()
        writer1.add_blank_page(width=200, height=200)
        buf1 = io.BytesIO()
        writer1.write(buf1)
        self.single_page_pdf_data = buf1.getvalue()

        # Create 2-page PDF
        writer2 = pypdf.PdfWriter()
        writer2.add_blank_page(width=200, height=200)
        writer2.add_blank_page(width=200, height=200)
        buf2 = io.BytesIO()
        writer2.write(buf2)
        self.multi_page_pdf_data = buf2.getvalue()

    def test_flipbook_rejects_single_page_pdf(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from main.forms import FlipbookForm

        pdf = SimpleUploadedFile('cover_poster.pdf', self.single_page_pdf_data, content_type='application/pdf')
        form = FlipbookForm(
            data={
                'title': 'Single Page Craft',
                'description': 'Description',
                'category': self.category.pk,
                'craft_category': 'Paper & cardboard crafts',
                'grade': 'Grade 1'
            },
            files={'pdf_file': pdf}
        )
        self.assertFalse(form.is_valid())
        self.assertIn('pdf_file', form.errors)
        self.assertTrue(any('at least 2 pages' in str(e) for e in form.errors['pdf_file']))

    def test_flipbook_rejects_image_as_pdf(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from main.forms import FlipbookForm

        fake_image = SimpleUploadedFile('craft_picture.jpg', b'fake image data', content_type='image/jpeg')
        form = FlipbookForm(
            data={
                'title': 'Invalid Craft',
                'description': 'Description',
                'category': self.category.pk,
                'craft_category': 'Paper & cardboard crafts',
                'grade': 'Grade 1'
            },
            files={'pdf_file': fake_image}
        )
        self.assertFalse(form.is_valid())
        self.assertIn('pdf_file', form.errors)
        self.assertTrue(any('valid PDF' in str(e) for e in form.errors['pdf_file']))

    def test_flipbook_accepts_multipage_pdf(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from main.forms import FlipbookForm

        pdf = SimpleUploadedFile('tutorial_book.pdf', self.multi_page_pdf_data, content_type='application/pdf')
        audio = SimpleUploadedFile('story.mp3', b'fake audio data', content_type='audio/mpeg')
        form = FlipbookForm(
            data={
                'title': 'Complete Multi-Page Craft Tutorial',
                'description': 'Description',
                'category': self.category.pk,
                'craft_category': 'Paper & cardboard crafts',
                'grade': 'Grade 1'
            },
            files={'pdf_file': pdf, 'audio_file': audio}
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_flipbook_grade_1_requires_audio(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from main.forms import FlipbookForm

        pdf = SimpleUploadedFile('tutorial_book.pdf', self.multi_page_pdf_data, content_type='application/pdf')
        form = FlipbookForm(
            data={
                'title': 'Grade 1 Craft without Audio',
                'description': 'Description',
                'category': self.category.pk,
                'craft_category': 'Paper & cardboard crafts',
                'grade': 'Grade 1'
            },
            files={'pdf_file': pdf}
        )
        self.assertFalse(form.is_valid())
        self.assertIn('audio_file', form.errors)
        self.assertTrue(any('Grade 1–3 flipbooks require an audio narration' in str(e) for e in form.errors['audio_file']))

    def test_flipbook_grade_4_does_not_require_audio(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from main.forms import FlipbookForm

        pdf = SimpleUploadedFile('tutorial_book.pdf', self.multi_page_pdf_data, content_type='application/pdf')
        form = FlipbookForm(
            data={
                'title': 'Grade 4 Craft without Audio',
                'description': 'Description',
                'category': self.category.pk,
                'craft_category': 'Paper & cardboard crafts',
                'grade': 'Grade 4'
            },
            files={'pdf_file': pdf}
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_flipbook_edit_without_new_file_keeps_existing(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from main.forms import FlipbookForm

        pdf = SimpleUploadedFile('initial.pdf', self.multi_page_pdf_data, content_type='application/pdf')
        audio = SimpleUploadedFile('story.mp3', b'fake audio data', content_type='audio/mpeg')
        flipbook = Flipbook.objects.create(
            title='Existing Book',
            description='Original',
            category=self.category,
            grade='Grade 1',
            pdf_file=pdf,
            audio_file=audio
        )

        form = FlipbookForm(
            data={
                'title': 'Existing Book Renamed',
                'description': 'Updated description',
                'category': self.category.pk,
                'craft_category': 'Paper & cardboard crafts',
                'grade': 'Grade 1'
            },
            instance=flipbook
        )
        self.assertTrue(form.is_valid(), form.errors)
        updated = form.save()
        self.assertEqual(updated.title, 'Existing Book Renamed')
        self.assertTrue(updated.pdf_file)
        self.assertTrue(updated.audio_file)


class TeacherCalendarIsolationTests(TestCase):
    def setUp(self):
        from .models import CalendarEvent
        self.client = Client()

        self.super_admin = User.objects.create_superuser(
            username='cal_admin',
            password='super_password123',
            email='cal_admin@gmail.com'
        )
        self.super_admin.profile.role = 'SUPER_ADMIN'
        self.super_admin.profile.is_approved = True
        self.super_admin.profile.save()

        self.teacher_a = User.objects.create_user(
            username='cal_teacher_a',
            password='strong_pass123',
            email='cal_teacher_a@gmail.com'
        )
        self.teacher_a.profile.role = 'TEACHER'
        self.teacher_a.profile.is_approved = True
        self.teacher_a.profile.save()

        self.teacher_b = User.objects.create_user(
            username='cal_teacher_b',
            password='strong_pass123',
            email='cal_teacher_b@gmail.com'
        )
        self.teacher_b.profile.role = 'TEACHER'
        self.teacher_b.profile.is_approved = True
        self.teacher_b.profile.save()

        self.student = User.objects.create_user(
            username='cal_student',
            password='strong_pass123',
            email='cal_student@gmail.com'
        )
        self.student.profile.role = 'CLIENT'
        self.student.profile.is_approved = True
        self.student.profile.save()

        self.teacher_event = CalendarEvent.objects.create(
            title='Teacher A Private Event',
            description='Private lesson reminder',
            date='2026-11-23',
            event_type='Event',
            author=self.teacher_a
        )
        self.admin_event = CalendarEvent.objects.create(
            title='School Holiday Admin',
            description='Official holiday',
            date='2026-11-25',
            event_type='Holiday',
            author=self.super_admin
        )

    def test_teacher_event_hidden_from_student_admin_and_other_teacher(self):
        # 1. Student sees admin event, NOT teacher event
        self.client.force_login(self.student)
        resp_student = self.client.get(reverse('calendar'))
        self.assertEqual(resp_student.status_code, 200)
        self.assertNotContains(resp_student, 'Teacher A Private Event')
        self.assertContains(resp_student, 'School Holiday Admin')

        # 2. Admin sees admin event, NOT teacher event
        self.client.force_login(self.super_admin)
        resp_admin = self.client.get(reverse('dashboard'))
        self.assertEqual(resp_admin.status_code, 200)
        self.assertNotContains(resp_admin, 'Teacher A Private Event')
        self.assertContains(resp_admin, 'School Holiday Admin')

        # 3. Teacher A sees ONLY their own event
        self.client.force_login(self.teacher_a)
        resp_ta = self.client.get(reverse('dashboard'))
        self.assertEqual(resp_ta.status_code, 200)
        self.assertContains(resp_ta, 'Teacher A Private Event')
        self.assertNotContains(resp_ta, 'School Holiday Admin')

        # 4. Teacher B sees neither Teacher A's event nor Admin's event
        self.client.force_login(self.teacher_b)
        resp_tb = self.client.get(reverse('dashboard'))
        self.assertEqual(resp_tb.status_code, 200)
        self.assertNotContains(resp_tb, 'Teacher A Private Event')
        self.assertNotContains(resp_tb, 'School Holiday Admin')

        # 5. Teacher B and Admin cannot edit/archive Teacher A's event
        edit_resp_tb = self.client.get(reverse('calendar_event_edit', kwargs={'pk': self.teacher_event.pk}))
        self.assertRedirects(edit_resp_tb, '/dashboard/#section-calendar', fetch_redirect_response=False)

        self.client.force_login(self.super_admin)
        edit_resp_admin = self.client.get(reverse('calendar_event_edit', kwargs={'pk': self.teacher_event.pk}))
        self.assertRedirects(edit_resp_admin, '/dashboard/#section-calendar', fetch_redirect_response=False)


class MiniActivityTests(TestCase):
    def setUp(self):
        import tempfile
        from django.test import override_settings

        self._temp_dir = tempfile.TemporaryDirectory()
        self._media_override = override_settings(MEDIA_ROOT=self._temp_dir.name)
        self._media_override.enable()

        self.client = Client()

        self.super_admin = User.objects.create_superuser(
            username='ma_admin',
            password='super_password123',
            email='ma_admin@gmail.com',
        )
        self.super_admin.profile.role = 'SUPER_ADMIN'
        self.super_admin.profile.is_approved = True
        self.super_admin.profile.save()

        self.teacher = User.objects.create_user(
            username='ma_teacher',
            password='strong_pass123',
            email='ma_teacher@gmail.com',
            first_name='Elena',
            last_name='Cruz',
        )
        self.teacher.profile.role = 'TEACHER'
        self.teacher.profile.is_approved = True
        self.teacher.profile.save()

        self.student_match = User.objects.create_user(
            username='ma_student_match',
            password='strong_pass123',
            email='ma_student1@gmail.com',
            first_name='Mina',
            last_name='Santos',
        )
        self.student_match.profile.role = 'CLIENT'
        self.student_match.profile.is_approved = True
        self.student_match.profile.grade_level = 'Grade 4'
        self.student_match.profile.section = 'RESILIENCE'
        self.student_match.profile.save()

        self.student_other = User.objects.create_user(
            username='ma_student_other',
            password='strong_pass123',
            email='ma_student2@gmail.com',
            first_name='Leo',
            last_name='Reyes',
        )
        self.student_other.profile.role = 'CLIENT'
        self.student_other.profile.is_approved = True
        self.student_other.profile.grade_level = 'Grade 5'
        self.student_other.profile.section = 'EAGER'
        self.student_other.profile.save()

    def tearDown(self):
        self._media_override.disable()
        self._temp_dir.cleanup()

    def test_mini_activity_lifecycle_tracking_and_resubmissions(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import MiniActivity, MiniActivitySubmission, MiniActivityTrackRecord

        # 1. Teacher creates a targeted mini activity with file & due date/time
        self.client.force_login(self.teacher)
        worksheet = SimpleUploadedFile('butterfly_sheet.pdf', b'%PDF-1.4 worksheet', content_type='application/pdf')
        create_resp = self.client.post(
            reverse('mini_activity_create'),
            {
                'title': 'Paper Butterfly Origami',
                'instructions': 'Fold and submit a photo of your butterfly.',
                'grade_level': 'Grade 4',
                'section': 'RESILIENCE',
                'due_date': '2026-12-20',
                'due_time': '16:30',
                'activity_file': worksheet,
            },
        )
        self.assertRedirects(create_resp, '/dashboard/#section-mini-activities', fetch_redirect_response=False)
        activity = MiniActivity.objects.get(title='Paper Butterfly Origami')
        self.assertEqual(activity.grade_level, 'Grade 4')
        self.assertEqual(activity.section, 'RESILIENCE')
        self.assertTrue(activity.activity_file)

        # 2. Teacher edits the mini activity
        edit_resp = self.client.post(
            reverse('mini_activity_edit', kwargs={'pk': activity.pk}),
            {
                'title': 'Paper Butterfly Origami v2',
                'instructions': 'Fold cleanly and label colors.',
                'grade_level': 'Grade 4',
                'section': 'RESILIENCE',
                'due_date': '2026-12-21',
                'due_time': '17:00',
            },
        )
        self.assertRedirects(edit_resp, '/dashboard/#section-mini-activities', fetch_redirect_response=False)
        activity.refresh_from_db()
        self.assertEqual(activity.title, 'Paper Butterfly Origami v2')

        # 3. Matching student sees landing notification widget & My Activities button on profile
        self.client.force_login(self.student_match)
        home_resp = self.client.get(reverse('home'))
        self.assertEqual(home_resp.status_code, 200)
        self.assertContains(home_resp, 'id="teacher-activity-widget"')
        self.assertContains(home_resp, 'Teacher Elena Cruz posted a new activity just for you!')
        self.assertContains(home_resp, reverse('mini_activity_detail', kwargs={'pk': activity.pk}))

        profile_resp = self.client.get(reverse('profile'))
        self.assertEqual(profile_resp.status_code, 200)
        self.assertContains(profile_resp, 'My Activities')

        # Non-matching student does NOT see the notification widget
        self.client.force_login(self.student_other)
        other_home_resp = self.client.get(reverse('home'))
        self.assertEqual(other_home_resp.status_code, 200)
        self.assertNotContains(other_home_resp, 'id="teacher-activity-widget"')
        self.assertNotContains(other_home_resp, 'posted a new activity just for you!')

        # 4. Matching student opens activity detail -> Track Record is recorded
        self.client.force_login(self.student_match)
        detail_resp = self.client.get(reverse('mini_activity_detail', kwargs={'pk': activity.pk}))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, 'Paper Butterfly Origami v2')
        track = MiniActivityTrackRecord.objects.get(activity=activity, student=self.student_match)
        self.assertEqual(track.open_count, 1)

        # Teacher sees open record in dashboard Track Records before submission
        self.client.force_login(self.teacher)
        dash_open_resp = self.client.get(reverse('dashboard'))
        self.assertEqual(dash_open_resp.status_code, 200)
        self.assertContains(dash_open_resp, 'Opened (1x)')
        self.assertContains(dash_open_resp, 'Mina Santos')

        # 5. Student submits Attempt #1 -> home notification disappears
        self.client.force_login(self.student_match)
        sub_1 = SimpleUploadedFile('attempt1.txt', b'first submission', content_type='text/plain')
        submit1_resp = self.client.post(
            reverse('mini_activity_submit', kwargs={'pk': activity.pk}),
            {'submitted_file': sub_1, 'notes': 'First try'},
        )
        self.assertRedirects(
            submit1_resp,
            reverse('mini_activity_detail', kwargs={'pk': activity.pk}),
            fetch_redirect_response=False,
        )

        home_after_submit = self.client.get(reverse('home'))
        self.assertNotContains(home_after_submit, 'id="teacher-activity-widget"')
        self.assertNotContains(home_after_submit, 'posted a new activity just for you!')

        # 6. Student resubmits Attempt #2 inside My Activities -> both attempts preserved
        my_act_resp = self.client.get(reverse('student_my_activities'))
        self.assertEqual(my_act_resp.status_code, 200)
        self.assertContains(my_act_resp, 'Paper Butterfly Origami v2')

        sub_2 = SimpleUploadedFile('attempt2.txt', b'second submission', content_type='text/plain')
        submit2_resp = self.client.post(
            reverse('mini_activity_submit', kwargs={'pk': activity.pk}),
            {'submitted_file': sub_2, 'notes': 'Improved try', 'next': 'my_activities'},
        )
        self.assertRedirects(submit2_resp, reverse('student_my_activities'), fetch_redirect_response=False)

        attempts = MiniActivitySubmission.objects.filter(activity=activity, student=self.student_match).order_by('attempt_number')
        self.assertEqual(attempts.count(), 2)
        self.assertEqual(list(attempts.values_list('attempt_number', flat=True)), [1, 2])
        self.assertIn('attempt1', attempts[0].file_name)
        self.assertIn('attempt2', attempts[1].file_name)

        # Teacher still sees BOTH Attempt #1 and Attempt #2 in dashboard
        self.client.force_login(self.teacher)
        dash_teacher = self.client.get(reverse('dashboard'))
        self.assertEqual(dash_teacher.status_code, 200)
        self.assertContains(dash_teacher, 'Attempt #1')
        self.assertContains(dash_teacher, 'Attempt #2')
        self.assertContains(dash_teacher, attempts[0].file_name)
        self.assertContains(dash_teacher, attempts[1].file_name)

        # Super Admin dashboard also renders cleanly without duplicate IDs
        self.client.force_login(self.super_admin)
        dash_admin = self.client.get(reverse('dashboard'))
        self.assertEqual(dash_admin.status_code, 200)







