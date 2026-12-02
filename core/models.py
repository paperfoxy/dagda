import json
from django.db import models
from django.utils import timezone


class Task(models.Model):
    STATUS_PENDING = "PENDING"
    STATUS_PROCESSING = "PROCESSING"
    STATUS_SUCCESS = "SUCCESS"
    STATUS_ERROR = "ERROR"

    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_PROCESSING, 'Processing'),
        (STATUS_SUCCESS, 'Success'),
        (STATUS_ERROR, 'Error'),
    ]

    user_input = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    step = models.IntegerField(default=0)
    max_steps = models.IntegerField(default=5)

    # We store the conversation history as JSON to allow resuming/inspection
    conversation_history = models.JSONField(default=list, blank=True)

    # Final result message
    result_message = models.TextField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Task {self.id}: {self.status} (Step {self.step})"

    @property
    def is_active(self):
        return self.status in [self.STATUS_PENDING, self.STATUS_PROCESSING]