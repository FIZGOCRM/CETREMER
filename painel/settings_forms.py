from django import forms
from sales.models import AsaasSalesFees
from users.models import SiteSettings

SECTIONS={
 'membros':['school_name','logo','support_email','whatsapp','terms_url','privacy_url'],
 'mentoria':['mentor_display_name','mentor_label','team_display_name'],
 'plano':['access_period_text'],
 'certificado':['signer_name','signer_role','signature_image'],
 'email':['email_from_name','email_from','email_host','email_port','email_username','email_password','email_use_tls'],
}
class SiteConfigurationForm(forms.ModelForm):
 email_password=forms.CharField(required=False,label='Nova senha do serviço de e-mail',widget=forms.PasswordInput(render_value=False))
 email_port=forms.IntegerField(min_value=1,max_value=65535,label='Porta do servidor')
 class Meta:
  model=SiteSettings
  fields=[field for fields in SECTIONS.values() for field in fields if field!='email_password']
  labels={'school_name':'Nome da escola','logo':'Logo da área de membros','support_email':'E-mail de suporte','whatsapp':'WhatsApp (somente números)','terms_url':'URL dos termos de uso','privacy_url':'URL da política de privacidade','mentor_display_name':'Nome exibido do mentor','mentor_label':'Etiqueta do mentor','team_display_name':'Nome exibido da equipe','access_period_text':'Texto explicativo do plano (não altera as datas)','signer_name':'Nome de quem assina','signer_role':'Cargo de quem assina','signature_image':'Imagem da assinatura','email_from_name':'Nome do remetente','email_from':'E-mail remetente','email_host':'Servidor de e-mail','email_username':'Usuário do serviço de e-mail','email_use_tls':'Usar TLS'}
 def __init__(self,*args,section='membros',**kwargs):
  super().__init__(*args,**kwargs)
  keys=SECTIONS.get(section,[]) if section is not None else set(self.data)|set(self.files)
  self.fields={key:field for key,field in self.fields.items() if key in keys}


class AsaasConnectionForm(forms.Form):
    asaas_api_key = forms.CharField(
        label="Chave da API", required=False, max_length=8192,
        widget=forms.PasswordInput(
            render_value=False, attrs={"autocomplete": "off", "spellcheck": "false"},
        ),
    )



class AsaasSalesFeesForm(forms.ModelForm):
    class Meta:
        model = AsaasSalesFees
        fields = (
            "pix_fee", "boleto_fee", "card_fixed_fee",
            "card_rate_single", "card_rate_two_to_six", "card_rate_seven_to_twelve",
            "pix_discount", "boleto_discount",
        )
        help_texts = {
            "pix_discount": "Desconto sobre o preço do curso antes da tarifa do Pix.",
            "boleto_discount": "Desconto sobre o preço do curso antes da tarifa do boleto.",
        }
