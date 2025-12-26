"""
Azure Translator service for bilingual support.
Handles translation between English and Arabic.
"""
import requests
import uuid
import logging
from typing import Optional

logger = logging.getLogger(__name__)


class AzureTranslator:
    """Handles text translation using Azure Translator API."""
    
    def __init__(self, subscription_key: str, region: str, endpoint: str):
        """
        Initialize Azure Translator.
        
        Args:
            subscription_key: Azure Translator API key
            region: Azure region (e.g., 'australiaeast')
            endpoint: Azure Translator endpoint URL
        """
        self.subscription_key = subscription_key
        self.region = region
        self.endpoint = endpoint
        
        if not subscription_key:
            raise ValueError("Azure Translator subscription key is required")
        
        logger.info(f"✅ Azure Translator initialized (region: {region})")
    
    async def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        """
        Translate text from source language to target language.
        
        Args:
            text: Text to translate
            source_lang: Source language code ('en' or 'ar')
            target_lang: Target language code ('en' or 'ar')
            
        Returns:
            Translated text
        """
        if not text or not text.strip():
            return text
        
        # Skip translation if source and target are the same
        if source_lang == target_lang:
            return text
        
        try:
            url = f"{self.endpoint}/translate"
            
            params = {
                "api-version": "3.0",
                "from": source_lang,
                "to": target_lang
            }
            
            headers = {
                "Ocp-Apim-Subscription-Key": self.subscription_key,
                "Ocp-Apim-Subscription-Region": self.region,
                "Content-Type": "application/json",
                "X-ClientTraceId": str(uuid.uuid4())
            }
            
            body = [{"text": text}]
            
            response = requests.post(url, params=params, headers=headers, json=body, timeout=10)
            response.raise_for_status()
            
            result = response.json()
            translated_text = result[0]["translations"][0]["text"]
            
            logger.debug(f"Translated ({source_lang}→{target_lang}): '{text[:50]}...' → '{translated_text[:50]}...'")
            
            return translated_text
            
        except requests.exceptions.RequestException as e:
            logger.error(f"Translation API error: {e}")
            # Return original text if translation fails
            return text
        except (KeyError, IndexError) as e:
            logger.error(f"Translation response parsing error: {e}")
            return text
        except Exception as e:
            logger.error(f"Unexpected translation error: {e}")
            return text
    
    def translate_sync(self, text: str, source_lang: str, target_lang: str) -> str:
        """
        Synchronous version of translate for non-async contexts.
        
        Args:
            text: Text to translate
            source_lang: Source language code ('en' or 'ar')
            target_lang: Target language code ('en' or 'ar')
            
        Returns:
            Translated text
        """
        if not text or not text.strip():
            return text
        
        if source_lang == target_lang:
            return text
        
        try:
            url = f"{self.endpoint}/translate"
            
            params = {
                "api-version": "3.0",
                "from": source_lang,
                "to": target_lang
            }
            
            headers = {
                "Ocp-Apim-Subscription-Key": self.subscription_key,
                "Ocp-Apim-Subscription-Region": self.region,
                "Content-Type": "application/json",
                "X-ClientTraceId": str(uuid.uuid4())
            }
            
            body = [{"text": text}]
            
            response = requests.post(url, params=params, headers=headers, json=body, timeout=10)
            response.raise_for_status()
            
            result = response.json()
            return result[0]["translations"][0]["text"]
            
        except Exception as e:
            logger.error(f"Translation error: {e}")
            return text
