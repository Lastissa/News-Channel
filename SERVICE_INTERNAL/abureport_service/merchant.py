"""
This file is in charge of handling all external purchase to vtpass
Though in the future, i can easily migrate to another service to support the project

so for easier miration , all vtpas function sbhould be in vtpass class
--------------------------------------------------------
should incase i want to migrate, i will just create another class and stop using vtpass class as the door
"""

from django.conf import settings
_SANDBOX_APIKEY = getattr(settings, "VTPASS_SANDBOX", None)

import requests, json


class _VtPass:
    """THIS CLASS HANDLE CURRENT ALL NEEDED MERCHANT FUNCTION"""
    def __init__(self, debug = True):
        self.url = "https://sandbox.vtpass.com" if debug else ""
    
    @property
    def headers(self):
        return {
                'api_key': _SANDBOX_APIKEY
                }
    @property
    def waec_service_url(self):
        return self.url + "/api/service-variations?serviceID=waec"
    
    def waec_scrathcard_purchase(self):
        "Return `statuscode, payload`"
        payload = requests.get(url=self.waec_service_url, headers=self.headers)
        print(self.waec_service_url)
        return payload.status_code, payload.json() or None
    


    
        
        
    

merchantDoor:object = _VtPass() # This is the openspace that any import want to be made from e.g import merchantDoor 


# TEST
"""
#####################################################
Testing each service we use goes in here so soon as i run this and i get any error, i know production will fail too
#####################################################
"""
_merchantDoorTest = _VtPass(debug=True)


# Test WAEC purchase
status, payload= _merchantDoorTest.waec_scrathcard_purchase()
print(status, payload)