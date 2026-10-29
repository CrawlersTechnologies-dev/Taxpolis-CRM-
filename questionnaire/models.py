from django.db import models

from securedata.fields import EncryptedTextField


class Questionnaire(models.Model):
    """The client's answers to the tax questionnaire (the questions are in schema.py).

    The answers hold dates of birth and SSN / ITIN numbers, so they are stored as one encrypted block.
    """

    case = models.OneToOneField('cases.Case', on_delete=models.CASCADE, related_name='questionnaire')
    answers = EncryptedTextField(null=True, blank=True)  # JSON
    complete = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)
