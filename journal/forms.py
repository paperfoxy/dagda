from django import forms


class EntryForm(forms.Form):
    text = forms.CharField(
        max_length=4000,
        strip=True,
        widget=forms.Textarea(
            attrs={"rows": 2, "placeholder": "e.g. bench 3x8 at 60, then a 5k run in 27 minutes"}
        ),
    )
