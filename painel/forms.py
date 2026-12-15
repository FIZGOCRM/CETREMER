"""Input contracts for management workflows."""

from urllib.parse import urlparse
from datetime import date
from django.utils import timezone

from django import forms
from django.core.validators import FileExtensionValidator

from courses.models import Course, Lesson, Module, CourseMaterial
from sales.models import Offer


class AccessPeriodForm(forms.Form):
    starts_on = forms.DateField(input_formats=["%Y-%m-%d"])
    paid_through = forms.DateField(input_formats=["%Y-%m-%d"])
    reference = forms.UUIDField()
    confirm_periods = forms.BooleanField(required=True)

    def clean(self):
        data = super().clean()
        start, last = data.get("starts_on"), data.get("paid_through")
        if start and last and last < start:
            raise forms.ValidationError("O último dia quitado deve ser igual ou posterior ao início.")
        if last == date.max:
            raise forms.ValidationError("Informe uma data final anterior a 31/12/9999.")
        return data


class PlanForm(forms.Form):
    action = forms.ChoiceField(choices=[(v, v) for v in ('create', 'end', 'reactivate', 'correct', 'note')])
    starts_on = forms.DateField(required=False)
    last_day = forms.DateField(required=False)
    end_date = forms.DateField(required=False)
    reason_code = forms.ChoiceField(required=False, choices=[('', 'Escolha'), ('withdrawal', 'Desistência'), ('nonpayment', 'Inadimplência'), ('student_request', 'Pedido do aluno'), ('other', 'Outro')])
    reason_text = forms.CharField(required=False)
    admin_note = forms.CharField(required=False)

    def clean(self):
        data = super().clean()
        required = {'create': ['starts_on'], 'correct': ['starts_on', 'last_day', 'reason_text'], 'end': ['end_date', 'reason_code'], 'reactivate': ['last_day']}
        for field in required.get(data.get('action'), []):
            if not data.get(field):
                self.add_error(field, 'Preencha este campo.')
        if data.get('last_day') == date.max:
            self.add_error('last_day', 'Informe uma data anterior a 31/12/9999.')
        return data


class CourseForm(forms.ModelForm):
    plan_months = forms.IntegerField(min_value=1, required=False, initial=12)
    price = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=0, required=False
    )

    class Meta:
        model = Course
        fields = [
            'plan_months',
            "title",
            "description",
            "category",
            "short_name",
            "cover_color",
            "workload_hours",
            "price",
            "learning_objectives",
            "target_audience",
            "live_meet_url",
            "live_calendar_url",
            "is_published",
            "cover_image",
        ]

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "%s")
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                continue
            widget.attrs["class"] = (
                "textarea"
                if isinstance(widget, forms.Textarea)
                else "select"
                if isinstance(widget, forms.Select)
                else "input"
            )

    def clean_price(self):
        return self.cleaned_data["price"] or 0

    def clean_plan_months(self):
        return self.cleaned_data['plan_months'] or 12

    def clean_live_calendar_url(self):
        url = self.cleaned_data["live_calendar_url"]
        if url and urlparse(url).hostname != "calendar.google.com":
            raise forms.ValidationError("Use o link público de uma agenda do Google.")
        return url


class MaterialCoverForm(forms.Form):
    cover = forms.ImageField(
        label="Capa do e-book",
        validators=[FileExtensionValidator(["jpg", "jpeg", "png", "webp"])],
        widget=forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
    )


class CourseMaterialForm(forms.ModelForm):
    class Meta:
        model = CourseMaterial
        fields = ['title','file','order']
        labels = {'title':'Título','file':'Arquivo PDF','order':'Ordem'}


class LessonForm(forms.ModelForm):
    status = forms.ChoiceField(choices=[('draft', 'Rascunho'), ('published', 'Publicado')], required=False)
    duration_minutes = forms.IntegerField(min_value=0, required=False)

    class Meta:
        model = Lesson
        fields = ["module", "title", "description", "video_url", 'status']

    def __init__(self, *args, course, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["module"].queryset = Module.objects.filter(course=course)

    def clean_video_url(self):
        url = self.cleaned_data["video_url"]
        if url and urlparse(url).hostname not in {
            "vimeo.com",
            "www.vimeo.com",
            "player.vimeo.com",
            "youtube.com",
            "www.youtube.com",
            "youtu.be",
        }:
            raise forms.ValidationError("Use um link do Vimeo ou YouTube.")
        return url

    def clean_status(self):
        return self.cleaned_data['status'] or self.instance.status or 'published'


class ModuleForm(forms.ModelForm):
    cover = forms.ImageField(required=False, label='Capa do módulo')
    status = forms.ChoiceField(choices=[('draft', 'Rascunho'), ('published', 'Publicado')], required=False)
    release_month = forms.IntegerField(min_value=1, required=False)

    class Meta:
        model = Module
        fields = ['title', 'status', 'release_month', 'cover']

    def clean_status(self):
        return self.cleaned_data['status'] or self.instance.status or 'published'

    def clean_release_month(self):
        return self.cleaned_data['release_month'] or self.instance.release_month or 1


class QuizQuestionForm(forms.Form):
    order = forms.IntegerField(min_value=1, label='Ordem')
    text = forms.CharField(widget=forms.Textarea, label='Pergunta')
    explanation = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 2}), label='Comentário geral (opcional)')
    correct = forms.ChoiceField(choices=[(key, key.upper()) for key in 'abcde'], label='Alternativa correta')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for key in 'abcde':
            self.fields['choice_'+key] = forms.CharField(label=f'Alternativa {key.upper()}', required=key in 'ab')
            self.fields['explanation_'+key] = forms.CharField(
                label=f'Justificativa da alternativa {key.upper()}', required=key in 'ab',
                widget=forms.Textarea(attrs={'rows': 2}),
            )
        self.fields['correct'] = self.fields.pop('correct')

    def clean(self):
        data = super().clean()
        keys = [key for key in 'abcde' if data.get('choice_'+key)]
        if keys != list('abcde'[:len(keys)]):
            self.add_error(None, 'Preencha as alternativas em sequência, começando por A.')
        for key in 'cde':
            if key in keys and not data.get('explanation_'+key):
                self.add_error('explanation_'+key, 'Explique esta alternativa.')
            if key not in keys and data.get('explanation_'+key):
                self.add_error('choice_'+key, 'Preencha a alternativa correspondente.')
        if data.get('correct') not in keys:
            self.add_error('correct', 'A correta deve ser uma alternativa preenchida.')
        data['choices'] = [data['choice_'+key] for key in keys]
        data['choice_explanations'] = [data.get('explanation_'+key, '') for key in keys]
        data['correct_index'] = keys.index(data['correct']) if data.get('correct') in keys else -1
        return data


class EnrollmentForm(forms.Form):
    email = forms.EmailField(max_length=254, required=False)
    full_name = forms.CharField(max_length=255, required=False)
    student_id = forms.IntegerField(min_value=1, required=False)
    course_id = forms.ModelChoiceField(queryset=Course.objects.all())

    def clean(self):
        data = super().clean()
        if not data.get("student_id") and not data.get("email"):
            raise forms.ValidationError("Informe o aluno ou um e-mail válido.")
        return data


class IdentifierForm(forms.Form):
    """Validate numeric identifiers before passing them to ORM filters."""

    student_id = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    course_id = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    module_id = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    lesson_id = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    aluno = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    curso = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    aula = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    nova = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)

class CourseBasicsForm(CourseForm):
    class Meta(CourseForm.Meta):
        fields=[name for name in CourseForm.Meta.fields if name not in ('price','live_meet_url','live_calendar_url')]

class CourseSaleForm(forms.ModelForm):
    access_days = forms.IntegerField(
        label="Prazo de acesso da compra (dias)", min_value=1,
        help_text="Conta a partir da confirmação do pagamento.",
    )

    class Meta:
        model = Offer
        fields = ("amount", "access_days", "is_active")
        labels = {"amount": "Preço cheio do curso (R$)", "is_active": "Habilitar venda avulsa"}
        help_texts = {"is_active": "A oferta pode ser usada quando o curso estiver publicado e a venda pública estiver liberada."}

    def clean_access_days(self):
        days = self.cleaned_data["access_days"]
        if days > (date.max - timezone.localdate()).days:
            raise forms.ValidationError("Informe um prazo de acesso menor.")
        return days


class LessonEditorForm(LessonForm):
    cover = forms.ImageField(required=False, label='Capa da aula')
    new_module_title = forms.CharField(max_length=200, required=False, label='Nome do novo módulo')
    duration_text=forms.CharField(label='Duração (min:seg)',max_length=12)
    ebook=forms.FileField(required=False,label='Enviar ou trocar e-book PDF')
    class Meta(LessonForm.Meta):
        fields = [*LessonForm.Meta.fields, 'cover']

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields['module'].required = False
        self.fields['module'].empty_label = 'Criar um módulo com o nome abaixo'
        seconds=self.instance.duration_seconds or 0
        self.initial['duration_text']=f'{seconds//60}:{seconds%60:02d}'

    def clean(self):
        data = super().clean()
        if 'module' in data and bool(data['module']) == bool(data.get('new_module_title')):
            raise forms.ValidationError('Escolha um módulo existente ou informe apenas o nome do novo módulo.')
        return data
    def clean_duration_text(self):
        value=self.cleaned_data['duration_text'].strip()
        parts=value.split(':')
        if len(parts) not in (2,3) or any(not part.isdigit() for part in parts):raise forms.ValidationError('Use min:seg ou hora:min:seg, por exemplo 12:05.')
        numbers=list(map(int,parts))
        if numbers[-1]>=60 or (len(numbers)==3 and numbers[-2]>=60):raise forms.ValidationError('Minutos e segundos após os dois-pontos devem ser menores que 60.')
        seconds=0
        for number in numbers:seconds=seconds*60+number
        return seconds
    def clean_ebook(self):
        from courses.validators import validate_pdf_file
        file=self.cleaned_data['ebook']
        if file:
            try:validate_pdf_file(file)
            except forms.ValidationError as exc:raise forms.ValidationError(exc.messages)
        return file
    def clean_video_url(self):
        url=self.cleaned_data['video_url']
        if not url:return url
        parsed=urlparse(url);parts=[part for part in parsed.path.split('/') if part]
        valid=(parsed.hostname in ('vimeo.com','www.vimeo.com') and parts and parts[0].isdigit()) or (parsed.hostname=='player.vimeo.com' and len(parts)>=2 and parts[0]=='video' and parts[1].isdigit())
        if not valid:raise forms.ValidationError('Use o link do vídeo do Vimeo (com o número do vídeo).')
        return url

class ManualEnrollmentForm(EnrollmentForm):
    starts_on=forms.DateField(label='Início original do plano',input_formats=['%Y-%m-%d','%d/%m/%Y'])
    last_day=forms.DateField(label='Último dia com acesso',required=False,input_formats=['%Y-%m-%d','%d/%m/%Y'])
    def clean(self):
        data=super().clean()
        start,end=data.get('starts_on'),data.get('last_day')
        if end==date.max:self.add_error('last_day','Informe uma data anterior a 31/12/9999.')
        if start and end and end<start:self.add_error('last_day','O fim deve ser igual ou posterior ao início.')
        return data
