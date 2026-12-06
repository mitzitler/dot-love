import json
import os

import boto3
from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_apigatewayv2_alpha as apigw
from aws_cdk import aws_certificatemanager as cert_manager
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambdaFx
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ses as ses
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subscriptions
from aws_cdk.aws_apigatewayv2_integrations_alpha import HttpLambdaIntegration
from constructs import Construct


# (Dot Love Core Stack)
#   This stack covers the core pieces of the Dot Love infra. This includes:
#     * DotLove API Gateway
#     * Gizmo user Service and associated Databases
#     * Spectaculo Registry Service and associated Databases
#     * DotLove SES & support infra to handle notifications
class DotLoveCoreStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        stack_env: str,
        ses_sns_arn: str,
        ses_sender_email: str,
        ses_admin_list: str,
        api_ssl_cert_arn: str,
        cdn_ssl_cert_arn: str,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        # NOTE: Staging env is dev backend with FE deployed to Netlify
        # Development environment (dev/prod)
        self.stack_env = stack_env

        ###################################################
        # SECRETS (stored in AWS SSM ParamStore)
        ###################################################
        boto_session = boto3.Session(profile_name="personal")
        self.ssm = boto_session.client("ssm", region_name="us-east-1")
        self.twilio_account_sid = self.obtain_ssm_client_secret(
            secret_name="/dot-love/twilio/account_sid"
        )
        # TODO: Make this dynamically take dev/prod based on config
        self.twilio_auth_token = self.obtain_ssm_client_secret(
            secret_name="/dot-love/twilio/auth-token/dev"
        )
        self.twilio_api_key_sid = self.obtain_ssm_client_secret(
            secret_name="/dot-love/twilio/api-key-sid/dev"
        )
        self.twilio_sender_number = self.obtain_ssm_client_secret(
            secret_name="/dot-love/twilio/sender-number"
        )
        self.internal_api_key = self.obtain_ssm_client_secret(
            secret_name="/dot-love/auth/internal-api-key"
        )
        # Handwrytten (thank-you card mailing, see miatun POST /send)
        self.handwrytten_config = {
            "handwrytten_api_key": self.obtain_ssm_client_secret(
                secret_name="/dot-love/handwrytten/api-key"
            ),
            "handwrytten_card_id": self.obtain_ssm_client_secret(
                secret_name="/dot-love/handwrytten/card-id"
            ),
            # font id from GET fonts/list, e.g. "hwJenna"
            "handwrytten_font_label": self.obtain_ssm_client_secret(
                secret_name="/dot-love/handwrytten/font-label"
            ),
            "handwrytten_wishes": self.obtain_ssm_client_secret(
                secret_name="/dot-love/handwrytten/wishes"
            ),
            # JSON return address: first_name, last_name, address1,
            # address2, city, state, zip
            "handwrytten_sender": self.obtain_ssm_client_secret(
                secret_name="/dot-love/handwrytten/sender"
            ),
        }
        self.contact_info = {
            "matthew": {
                "phone": self.obtain_ssm_client_secret(
                    secret_name="/dot-love/guests/contact/matthew/phone"
                ),
                "email": self.obtain_ssm_client_secret(
                    secret_name="/dot-love/guests/contact/matthew/email"
                ),
            },
            "mitzi": {
                "phone": self.obtain_ssm_client_secret(
                    secret_name="/dot-love/guests/contact/mitzi/phone"
                ),
                "email": self.obtain_ssm_client_secret(
                    secret_name="/dot-love/guests/contact/mitzi/email"
                ),
            },
            "ginny": {
                "phone": self.obtain_ssm_client_secret(
                    secret_name="/dot-love/guests/contact/ginny/phone"
                ),
            },
            "address": self.obtain_ssm_client_secret(
                secret_name="/dot-love/guests/contact/address"
            ),
        }

        ##################################################
        # DOMAIN SETUP
        ##################################################
        self.api_domain_cert = cert_manager.Certificate.from_certificate_arn(
            self, "api_dot_love_domain_cert", api_ssl_cert_arn
        )
        self.cdn_domain_cert = cert_manager.Certificate.from_certificate_arn(
            self, "cdn_dot_love_domain_cert", cdn_ssl_cert_arn
        )

        ###################################################
        # DATABASES (Dynamo)
        ###################################################
        # Create Users database
        self.dot_love_user_table = self.create_dot_love_user_table()
        # Create RegistryItem database
        self.dot_love_registry_item_table = self.create_dot_love_registry_item_table()
        # Create RegistryClaim database
        self.dot_love_registry_claim_table = self.create_dot_love_registry_claim_table()
        # Create Survey Results database
        self.dot_love_survey_results_table = self.create_dot_love_survey_results_table()
        # Create Scoreboard database
        self.dot_love_scoreboard_table = self.create_dot_love_scoreboard_table()
        # Create Letters database
        self.dot_love_letters_table = self.create_dot_love_letters_table()
        # Create Letters Disjoined-Pairs database
        self.dot_love_letters_disjoined_pairs_table = (
            self.create_dot_love_letters_disjoined_pairs_table()
        )

        ###################################################
        # DOT LOVE API GATEWAY 🖥
        ###################################################
        # Create global dependency layer
        self.create_global_dependency_layer()

        # Create API Gateway
        self.dot_love_api_gw = self.create_dot_love_api_gw(
            ssl_cert=self.api_domain_cert
        )

        ###################################################
        # GIZMO USER SERVICE 🐱
        ###################################################
        # Create Gizmo Service Lambda and associate w/ API Gateway
        self.dot_love_gizmo_lambda = self.create_dot_love_gizmo_lambda(
            user_table=self.dot_love_user_table,
            survey_results_table=self.dot_love_survey_results_table,
            ses_sender_email=ses_sender_email,
            ses_admin_list=ses_admin_list,
            twilio_auth_token=self.twilio_auth_token,
            twilio_account_sid=self.twilio_account_sid,
            twilio_api_key_sid=self.twilio_api_key_sid,
            twilio_sender_number=self.twilio_sender_number,
            contact_info=self.contact_info,
            internal_api_key=self.internal_api_key,
        )
        # Tie Gizmo Lambda to API Gateway
        self.add_gizmo_routes_to_api_gw(
            dot_love_api_gw=self.dot_love_api_gw,
            gizmo_lambda=self.dot_love_gizmo_lambda["function"],
        )

        ###################################################
        # SPECTACULO REGISTRY SERVICE 🌠
        ###################################################
        # Create Spectaculo Service Lambda and associate w/ API Gateway
        self.dot_love_spectaculo_lambda = self.create_dot_love_spectaculo_lambda(
            registry_item_table=self.dot_love_registry_item_table,
            registry_claim_table=self.dot_love_registry_claim_table,
        )
        # Tie Spectaculo Lambda to API Gateway
        self.add_spectaculo_routes_to_api_gw(
            dot_love_api_gw=self.dot_love_api_gw,
            spectaculo_lambda=self.dot_love_spectaculo_lambda["function"],
        )

        ###################################################
        # DAPHNE GAME SERVICE 🎮
        ###################################################
        # Create Daphne Service Lambda and associate w/ API Gateway
        self.dot_love_daphne_lambda = self.create_dot_love_daphne_lambda(
            scoreboard_table=self.dot_love_scoreboard_table,
        )
        # Tie Daphne Lambda to API Gateway
        self.add_daphne_routes_to_api_gw(
            dot_love_api_gw=self.dot_love_api_gw,
            daphne_lambda=self.dot_love_daphne_lambda["function"],
        )

        ###################################################
        # MIATUN THANK YOU LETTERS SERVICE 💌
        ###################################################
        # Create Miatun Service Lambda and associate w/ API Gateway
        self.dot_love_miatun_lambda = self.create_dot_love_miatun_lambda(
            user_table=self.dot_love_user_table,
            registry_item_table=self.dot_love_registry_item_table,
            registry_claim_table=self.dot_love_registry_claim_table,
            letters_table=self.dot_love_letters_table,
            letters_disjoined_pairs_table=self.dot_love_letters_disjoined_pairs_table,
        )
        # Tie Miatun Lambda to API Gateway
        self.add_miatun_routes_to_api_gw(
            dot_love_api_gw=self.dot_love_api_gw,
            miatun_lambda=self.dot_love_miatun_lambda["function"],
        )

        # Set Stripe environment variables for the Spectaculo Lambda
        # TODO: Replace empty strings with actual values:
        # 1. Create Stripe account and get API key
        # 2. Store API key in SSM Parameter Store at /dot-love/stripe/secret-key
        # 3. Create webhook endpoint in Stripe dashboard pointing to /spectaculo/payment/webhook
        # 4. Store webhook secret in SSM Parameter Store at /dot-love/stripe/webhook-secret
        # 5. Update these environment variables to use those SSM parameters
        self.dot_love_spectaculo_lambda["function"].add_environment(
            key="STRIPE_SECRET",
            value=self.internal_api_key,
        )
        self.dot_love_spectaculo_lambda["function"].add_environment(
            key="STRIPE_WEBHOOK_SECRET",
            value=self.internal_api_key,
        )
        # Create s3 bucket to store registry item images
        self.create_dot_love_registry_item_img_s3()
        # Create s3 bucket to store game assets
        self.dot_love_game_assets_s3 = self.create_dot_love_game_assets_s3()

        ###################################################
        # DOT LOVE EMAIL HANDLING (SES, SNS, S3, Lambda) 📧
        ###################################################
        # Create S3 to store bounce and complaints
        self.dot_love_ses_s3 = self.create_dot_love_ses_s3()
        # Create Lambda to store bounce + complaints in S3
        self.dot_love_ses_lambda = self.create_dot_love_ses_lambda(
            self.dot_love_ses_s3, ses_sns_arn
        )
        # Initialize AmazonSES and grant Send permissions to the Gizmo Lambda
        self.dot_love_ses_config_set = self.create_dot_love_ses_config_set(
            self.dot_love_gizmo_lambda
        )

        ###################################################
        # DOT LOVE MEDIA ETC S3 📷
        ###################################################
        # Create S3 to store bounce and complaints
        self.dot_love_website_media_s3 = self.create_dot_love_website_media_etc_s3()
        self.dot_love_website_react_s3 = self.create_dot_love_website_react_s3()
        self.create_dot_love_cdn(
            self.dot_love_website_media_s3,
            self.dot_love_website_react_s3,
            self.dot_love_game_assets_s3,
            self.cdn_domain_cert,
        )

    ###################################################
    # DOT LOVE DATABASES
    ###################################################
    def create_dot_love_user_table(self):
        # Create User table
        user_table = dynamodb.Table(
            scope=self,
            id=f"{self.stack_env}-users",
            # PK: composite first_last
            partition_key=dynamodb.Attribute(
                name="first_last",
                type=dynamodb.AttributeType.STRING,
            ),
            removal_policy=RemovalPolicy.RETAIN,
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
        )

        # Search users by guest link
        user_table.add_global_secondary_index(
            index_name="guest-link-lookup-index",
            partition_key=dynamodb.Attribute(
                name="guest_link",
                type=dynamodb.AttributeType.STRING,
            ),
        )

        return user_table

    def create_dot_love_registry_item_table(self):
        registry_item_table = dynamodb.Table(
            scope=self,
            id=f"{self.stack_env}-registry_items",
            # PK: id, a guid
            partition_key=dynamodb.Attribute(
                name="id",
                type=dynamodb.AttributeType.STRING,
            ),
            removal_policy=RemovalPolicy.RETAIN,
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
        )

        return registry_item_table

    def create_dot_love_registry_claim_table(self):
        registry_claim_table = dynamodb.Table(
            scope=self,
            id=f"{self.stack_env}-registry_claims",
            # PK: id, a guid
            partition_key=dynamodb.Attribute(
                name="id",
                type=dynamodb.AttributeType.STRING,
            ),
            removal_policy=RemovalPolicy.RETAIN,
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
        )

        # Search registry claim by claimant (composite first_last)
        registry_claim_table.add_global_secondary_index(
            index_name="claimant-id-lookup-index",
            partition_key=dynamodb.Attribute(
                name="claimant_id",
                type=dynamodb.AttributeType.STRING,
            ),
            projection_type=dynamodb.ProjectionType.ALL,
        )

        # Search registry claim by item id
        registry_claim_table.add_global_secondary_index(
            index_name="item-id-lookup-index",
            partition_key=dynamodb.Attribute(
                name="item_id",
                type=dynamodb.AttributeType.STRING,
            ),
            projection_type=dynamodb.ProjectionType.ALL,
        )

        return registry_claim_table

    def create_dot_love_survey_results_table(self):
        survey_results_table = dynamodb.Table(
            scope=self,
            id=f"{self.stack_env}-survey_results",
            # PK: composite first_last (same as user table)
            partition_key=dynamodb.Attribute(
                name="first_last",
                type=dynamodb.AttributeType.STRING,
            ),
            removal_policy=RemovalPolicy.RETAIN,
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
        )

        return survey_results_table

    def create_dot_love_scoreboard_table(self):
        scoreboard_table = dynamodb.Table(
            scope=self,
            id=f"{self.stack_env}-scoreboard",
            # PK: game name (e.g., "militsa", "pritham")
            partition_key=dynamodb.Attribute(
                name="game",
                type=dynamodb.AttributeType.STRING,
            ),
            # SK: date#score#first_last for efficient querying by date and score
            # Format: "2025-10-27#00450#fake_name" (zero-padded score for lexicographic sorting)
            sort_key=dynamodb.Attribute(
                name="date_score_user",
                type=dynamodb.AttributeType.STRING,
            ),
            removal_policy=RemovalPolicy.RETAIN,
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
        )

        return scoreboard_table

    def create_dot_love_letters_table(self):
        letters_table = dynamodb.Table(
            scope=self,
            id=f"{self.stack_env}-letters",
            # PK: id. For claims-sync rows this is the source registry_claims
            # (or registry_items, for the no-claim fallback) row's own id, so
            # re-syncing upserts in place instead of duplicating.
            partition_key=dynamodb.Attribute(
                name="id",
                type=dynamodb.AttributeType.STRING,
            ),
            removal_policy=RemovalPolicy.RETAIN,
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
        )

        return letters_table

    def create_dot_love_letters_disjoined_pairs_table(self):
        letters_disjoined_pairs_table = dynamodb.Table(
            scope=self,
            id=f"{self.stack_env}-letters_disjoined_pairs",
            # PK: pair_key, canonical "sorted(first_last_a, first_last_b)"
            # joined by "|". Presence of a row means: don't merge this
            # claimant pair into one thank-you letter, even though
            # guest_pair_first_last on the User table still pairs them (that
            # field drives real RSVP date-pairing elsewhere and is
            # intentionally left untouched by this feature).
            partition_key=dynamodb.Attribute(
                name="pair_key",
                type=dynamodb.AttributeType.STRING,
            ),
            removal_policy=RemovalPolicy.RETAIN,
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
        )

        return letters_disjoined_pairs_table

    ###################################################
    # DOT LOVE SERVICES
    ###################################################
    def create_dot_love_gizmo_lambda(
        self,
        user_table,
        survey_results_table,
        ses_sender_email,
        ses_admin_list,
        twilio_auth_token,
        twilio_account_sid,
        twilio_api_key_sid,
        twilio_sender_number,
        contact_info,
        internal_api_key,
    ):
        gizmo_lambda_role = iam.Role(
            scope=self,
            id=f"{self.stack_env}-dot-love-gizmo-service-role",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Lambda Role with access to User and Survey Results tables",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )

        # Grant db access
        user_table.grant_read_write_data(gizmo_lambda_role)
        survey_results_table.grant_read_write_data(gizmo_lambda_role)

        gizmo_lambda = lambdaFx.Function(
            scope=self,
            id=f"{self.stack_env}-dot-love-gizmo-service",
            runtime=lambdaFx.Runtime.PYTHON_3_11,
            handler="index.handler",
            role=gizmo_lambda_role,
            code=lambdaFx.Code.from_asset("infra/lambda/gizmo/"),
            description="DotLove Gizmo Service, to handle user actions",
            environment={
                # Lambda Powertools
                "POWERTOOLS_SERVICE_NAME": "gizmo",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "TZ": "US/Eastern",
                # Resource ARNs
                "user_table_name": user_table.table_name,
                "survey_results_table_name": survey_results_table.table_name,
                # SES Email config
                "ses_sender_email": ses_sender_email,
                "ses_admin_list": ses_admin_list,
                # twilio config
                "twilio_auth_token": twilio_auth_token,
                "twilio_account_sid": twilio_account_sid,
                "twilio_api_key_sid": twilio_api_key_sid,
                "twilio_sender_number": twilio_sender_number,
                # contact info
                "mitzi_email": contact_info["mitzi"]["email"],
                "mitzi_phone": contact_info["mitzi"]["phone"],
                "matthew_email": contact_info["matthew"]["email"],
                "matthew_phone": contact_info["matthew"]["phone"],
                "ginny_phone": contact_info["ginny"]["phone"],
                # for plus-one guest checking
                "open_plus_one_code": "unf",
                # for internal routes
                "internal_api_key": internal_api_key,
            },
            layers=[self.global_lambda_layer],
            memory_size=512,
            timeout=Duration.seconds(15),
        )

        return {"function": gizmo_lambda, "role": gizmo_lambda_role}

    def create_dot_love_spectaculo_lambda(
        self,
        registry_item_table,
        registry_claim_table,
    ):
        spectaculo_lambda_role = iam.Role(
            scope=self,
            id=f"{self.stack_env}-dot-love-spectaculo-service-role",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Lambda Role with access to User table",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )

        # Grant db access
        registry_item_table.grant_read_write_data(spectaculo_lambda_role)
        registry_claim_table.grant_read_write_data(spectaculo_lambda_role)

        spectaculo_lambda = lambdaFx.Function(
            scope=self,
            id=f"{self.stack_env}-dot-love-spectaculo-service",
            runtime=lambdaFx.Runtime.PYTHON_3_11,
            handler="index.handler",
            role=spectaculo_lambda_role,
            code=lambdaFx.Code.from_asset("infra/lambda/spectaculo/"),
            description="DotLove Spectaculo Service, to handle the registry",
            environment={
                # For getting registry data
                "registry_item_table_name": registry_item_table.table_name,
                "registry_claim_table_name": registry_claim_table.table_name,
                # Lambda Powertools
                "POWERTOOLS_SERVICE_NAME": "spectaculo",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "TZ": "US/Eastern",
                # for calling gizmo
                "internal_api_key": self.internal_api_key,
                # contact info
                "mitzi_email": self.contact_info["mitzi"]["email"],
                "mitzi_phone": self.contact_info["mitzi"]["phone"],
                "matthew_email": self.contact_info["matthew"]["email"],
                "matthew_phone": self.contact_info["matthew"]["phone"],
                "mitzi_matthew_address": self.contact_info["address"],
                # to communicate to gizmo
                "api_base_url": "https://api.mitzimatthew.love",
            },
            layers=[self.global_lambda_layer],
            memory_size=512,
            timeout=Duration.seconds(15),
        )

        return {"function": spectaculo_lambda, "role": spectaculo_lambda_role}

    def create_dot_love_daphne_lambda(self, scoreboard_table):
        daphne_lambda_role = iam.Role(
            scope=self,
            id=f"{self.stack_env}-dot-love-daphne-service-role",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Lambda Role with access to User table for scoreboard",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )

        # Grant db access to user table and scoreboard table
        self.dot_love_user_table.grant_read_write_data(daphne_lambda_role)
        scoreboard_table.grant_read_write_data(daphne_lambda_role)

        daphne_lambda = lambdaFx.Function(
            scope=self,
            id=f"{self.stack_env}-dot-love-daphne-service",
            runtime=lambdaFx.Runtime.PYTHON_3_11,
            handler="index.handler",
            role=daphne_lambda_role,
            code=lambdaFx.Code.from_asset("infra/lambda/daphne/"),
            description="DotLove Daphne Service, to handle the game scoreboard",
            environment={
                # For getting scoreboard data from user table
                "user_table_name": self.dot_love_user_table.table_name,
                # For scoreboard data with daily/global leaderboards
                "scoreboard_table_name": scoreboard_table.table_name,
                # Lambda Powertools
                "POWERTOOLS_SERVICE_NAME": "daphne",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "TZ": "US/Eastern",
                # For calling gizmo
                "internal_api_key": self.internal_api_key,
                "api_base_url": "https://api.mitzimatthew.love",
            },
            layers=[self.global_lambda_layer],
            memory_size=512,
            timeout=Duration.seconds(15),
        )

        return {"function": daphne_lambda, "role": daphne_lambda_role}

    def create_dot_love_miatun_lambda(
        self,
        user_table,
        registry_item_table,
        registry_claim_table,
        letters_table,
        letters_disjoined_pairs_table,
    ):
        miatun_lambda_role = iam.Role(
            scope=self,
            id=f"{self.stack_env}-dot-love-miatun-service-role",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Lambda Role with read access to user/registry tables and read/write access to the letters table",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )

        # Grant db access
        user_table.grant_read_data(miatun_lambda_role)
        registry_item_table.grant_read_data(miatun_lambda_role)
        registry_claim_table.grant_read_data(miatun_lambda_role)
        letters_table.grant_read_write_data(miatun_lambda_role)
        letters_disjoined_pairs_table.grant_read_write_data(miatun_lambda_role)

        miatun_lambda = lambdaFx.Function(
            scope=self,
            id=f"{self.stack_env}-dot-love-miatun-service",
            runtime=lambdaFx.Runtime.PYTHON_3_11,
            handler="index.handler",
            role=miatun_lambda_role,
            code=lambdaFx.Code.from_asset("infra/lambda/miatun/"),
            description="DotLove Miatun Service, to manage thank-you letters",
            environment={
                # For joining gifts to guests
                "user_table_name": user_table.table_name,
                "registry_item_table_name": registry_item_table.table_name,
                "registry_claim_table_name": registry_claim_table.table_name,
                # Where letter records are stored
                "letters_table_name": letters_table.table_name,
                # Pairs excluded from household grouping despite
                # guest_pair_first_last (see POST /miatun/disjoin)
                "letters_disjoined_pairs_table_name": letters_disjoined_pairs_table.table_name,
                # Lambda Powertools
                "POWERTOOLS_SERVICE_NAME": "miatun",
                "POWERTOOLS_LOG_LEVEL": "INFO",
                "TZ": "US/Eastern",
                # Admin route auth
                "internal_api_key": self.internal_api_key,
                # Card mailing (POST /send, /send-one)
                **self.handwrytten_config,
            },
            layers=[self.global_lambda_layer],
            memory_size=512,
            # /send makes several Handwrytten calls; stays under the 30s
            # API Gateway HTTP API integration limit
            timeout=Duration.seconds(29),
        )

        return {"function": miatun_lambda, "role": miatun_lambda_role}

    def create_dot_love_ses_lambda(self, dot_love_ses_s3, ses_sns_arn):
        # Create lambda Role
        ses_lambda_role = iam.Role(
            scope=self,
            id=f"{self.stack_env}-dot-love-ses-notif-lambda-role",
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="SES Notification Lambda Role",
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                ),
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaVPCAccessExecutionRole"
                ),
            ],
        )

        # Grant s3 write access
        dot_love_ses_s3["bucket"].grant_read_write(ses_lambda_role)

        # Create lambda
        ses_lambda = lambdaFx.Function(
            scope=self,
            id=f"{self.stack_env}-dot-love-ses-notif-lambda",
            runtime=lambdaFx.Runtime.PYTHON_3_11,
            handler="index.handler",
            role=ses_lambda_role,
            code=lambdaFx.Code.from_asset("infra/lambda/ses/"),  # TODO:
            description="DotLove SES Notification Lambda, to handle: Bounce, Received, and Compliant notifications",
            environment={
                "ses_s3_bucket_name": dot_love_ses_s3["bucket"].bucket_name,
            },
            timeout=Duration.seconds(15),
        )

        # Subscribe lambda to SES Topic that notifies of email Received/Bounce/Complaint
        topic = sns.Topic.from_topic_arn(
            self,
            id="dot-love-ses-notif-sns",
            topic_arn=ses_sns_arn,
        )
        topic.add_subscription(subscriptions.LambdaSubscription(ses_lambda))

        return {"function": ses_lambda, "role": ses_lambda_role}

    ###################################################
    # DOT LOVE API GATEWAY ORCHESTRATION
    ###################################################
    def create_dot_love_api_gw(self, ssl_cert):
        domain_name = apigw.DomainName(
            scope=self,
            id=f"{self.stack_env}-domain-name",
            domain_name="api.mitzimatthew.love",
            certificate=ssl_cert,
        )

        # Create DotLove API Gateway
        dot_love_api = apigw.HttpApi(
            scope=self,
            id=f"{self.stack_env}-dot-love-api",
            description="DotLove API Gateway",
            # Only the throttled "prod" stage below, served at api.mitzimatthew.love.
            # The auto-created $default stage would expose the same routes,
            # unthrottled, at the raw execute-api URL.
            create_default_stage=False,
            cors_preflight=apigw.CorsPreflightOptions(
                allow_headers=["*"],
                allow_methods=[
                    apigw.CorsHttpMethod.GET,
                    apigw.CorsHttpMethod.HEAD,
                    apigw.CorsHttpMethod.OPTIONS,
                    apigw.CorsHttpMethod.POST,
                    apigw.CorsHttpMethod.PATCH,
                    apigw.CorsHttpMethod.DELETE,
                ],
                # NOTE: Should be fine for the calls I make from Spectaculo to Gizmo, we'll see
                allow_origins=["*"],
                max_age=Duration.days(10),
            ),
        )
        main_api_stage = apigw.HttpStage(
            scope=self,
            id=f"{self.stack_env}-dot-love-api-stage",
            http_api=dot_love_api,
            stage_name="prod",
            auto_deploy=True,
            # Stage-wide cap so a script hammering the API can't run up Lambda,
            # Twilio or Handwrytten costs. Real traffic (a few hundred guests,
            # a few calls per page load) stays far below this.
            throttle=apigw.ThrottleSettings(rate_limit=50, burst_limit=100),
            domain_mapping=apigw.DomainMappingOptions(domain_name=domain_name),
        )

        # this is needed for the cname record!!!
        # Host: api
        # Value: this value
        CfnOutput(
            self,
            "create a CNAME record: host = api value",
            value=domain_name.regional_domain_name,
            description="apigw regional domain name for mitzimatthew.love",
        )

        return dot_love_api

    def add_gizmo_routes_to_api_gw(self, dot_love_api_gw, gizmo_lambda):
        # Create DotLove Gizmo Service lambda association
        gizmo_service_integration = HttpLambdaIntegration(
            f"{self.stack_env}-dot-love-gizmo-service", gizmo_lambda
        )

        # Create Gizmo API routes
        #
        # Health check
        dot_love_api_gw.add_routes(
            path="/gizmo/ping",
            methods=[apigw.HttpMethod.GET],
            integration=gizmo_service_integration,
        )
        #
        # Login a user
        dot_love_api_gw.add_routes(
            path="/gizmo/user",
            methods=[apigw.HttpMethod.GET],
            integration=gizmo_service_integration,
        )
        #
        # Register a new user
        dot_love_api_gw.add_routes(
            path="/gizmo/user",
            methods=[apigw.HttpMethod.POST],
            integration=gizmo_service_integration,
        )
        #
        # Update a user's info
        dot_love_api_gw.add_routes(
            path="/gizmo/user",
            methods=[apigw.HttpMethod.PATCH],
            integration=gizmo_service_integration,
        )
        #
        # Get user by guest link, using a query param (?code={})
        dot_love_api_gw.add_routes(
            path="/gizmo/user/guest",
            methods=[apigw.HttpMethod.GET],
            integration=gizmo_service_integration,
        )
        #
        # Get all users
        dot_love_api_gw.add_routes(
            path="/gizmo/user/list",
            methods=[apigw.HttpMethod.GET],
            integration=gizmo_service_integration,
        )
        #
        # Email a user
        dot_love_api_gw.add_routes(
            path="/gizmo/email",
            methods=[apigw.HttpMethod.POST],
            integration=gizmo_service_integration,
        )
        #
        # Text a user
        dot_love_api_gw.add_routes(
            path="/gizmo/text",
            methods=[apigw.HttpMethod.POST],
            integration=gizmo_service_integration,
        )
        #
        # Text a cohort of users based on filter
        dot_love_api_gw.add_routes(
            path="/gizmo/text/cohort",
            methods=[apigw.HttpMethod.POST],
            integration=gizmo_service_integration,
        )
        #
        # Email a cohort of users based on filter
        dot_love_api_gw.add_routes(
            path="/gizmo/email/cohort",
            methods=[apigw.HttpMethod.POST],
            integration=gizmo_service_integration,
        )
        #
        # Submit survey
        dot_love_api_gw.add_routes(
            path="/gizmo/survey",
            methods=[apigw.HttpMethod.POST, apigw.HttpMethod.GET],
            integration=gizmo_service_integration,
        )
        #
        # Get all surveys (admin)
        dot_love_api_gw.add_routes(
            path="/gizmo/survey/all",
            methods=[apigw.HttpMethod.GET],
            integration=gizmo_service_integration,
        )

        return

    def add_spectaculo_routes_to_api_gw(self, dot_love_api_gw, spectaculo_lambda):
        # Create DotLove Spetaculo Service lambda association
        spectaculo_service_integration = HttpLambdaIntegration(
            f"{self.stack_env}-dot-love-spectaculo-service", spectaculo_lambda
        )

        # Create Spectaculo API routes
        #
        # POST /claim
        # Create a registry claim
        dot_love_api_gw.add_routes(
            path="/spectaculo/claim",
            methods=[apigw.HttpMethod.POST],
            integration=spectaculo_service_integration,
        )
        #
        # PATCH /claim
        # Update a registry claim
        dot_love_api_gw.add_routes(
            path="/spectaculo/claim",
            methods=[apigw.HttpMethod.PATCH],
            integration=spectaculo_service_integration,
        )
        #
        # GET /claim
        # Get claims for a user
        dot_love_api_gw.add_routes(
            path="/spectaculo/claim",
            methods=[apigw.HttpMethod.GET],
            integration=spectaculo_service_integration,
        )
        #
        # Get all claims
        dot_love_api_gw.add_routes(
            path="/spectaculo/claim/list",
            methods=[apigw.HttpMethod.GET],
            integration=spectaculo_service_integration,
        )
        #
        # GET /item
        # Get all registry items
        dot_love_api_gw.add_routes(
            path="/spectaculo/item",
            methods=[apigw.HttpMethod.GET],
            integration=spectaculo_service_integration,
        )
        #
        # GET /item/{item_id}
        # Get a single registry item
        dot_love_api_gw.add_routes(
            path="/spectaculo/item/{item_id}",
            methods=[apigw.HttpMethod.GET],
            integration=spectaculo_service_integration,
        )
        #
        # POST /item
        # Create registry item
        dot_love_api_gw.add_routes(
            path="/spectaculo/item",
            methods=[apigw.HttpMethod.POST],
            integration=spectaculo_service_integration,
        )
        #
        # PATCH /item
        # Create an item
        dot_love_api_gw.add_routes(
            path="/spectaculo/item",
            methods=[apigw.HttpMethod.PATCH],
            integration=spectaculo_service_integration,
        )
        #
        # /payment + /payment/create (alias used by the frontend)
        # Create payment intent
        dot_love_api_gw.add_routes(
            path="/spectaculo/payment",
            methods=[apigw.HttpMethod.POST],
            integration=spectaculo_service_integration,
        )
        dot_love_api_gw.add_routes(
            path="/spectaculo/payment/create",
            methods=[apigw.HttpMethod.POST],
            integration=spectaculo_service_integration,
        )
        #
        # /payment/webhook
        # Handle Stripe webhooks
        dot_love_api_gw.add_routes(
            path="/spectaculo/payment/webhook",
            methods=[apigw.HttpMethod.POST],
            integration=spectaculo_service_integration,
        )

        return

    def add_daphne_routes_to_api_gw(self, dot_love_api_gw, daphne_lambda):
        # Create DotLove Daphne Service lambda association
        daphne_service_integration = HttpLambdaIntegration(
            f"{self.stack_env}-dot-love-daphne-service", daphne_lambda
        )

        # Create Daphne API routes
        #
        # GET /scoreboard/daily
        # Get top 5 scores for a specific date
        dot_love_api_gw.add_routes(
            path="/daphne/scoreboard/daily",
            methods=[apigw.HttpMethod.GET],
            integration=daphne_service_integration,
        )
        #
        # GET /scoreboard
        # Get top 5 all-time high scores
        dot_love_api_gw.add_routes(
            path="/daphne/scoreboard",
            methods=[apigw.HttpMethod.GET],
            integration=daphne_service_integration,
        )
        #
        # POST /score
        # Submit a new score
        dot_love_api_gw.add_routes(
            path="/daphne/score",
            methods=[apigw.HttpMethod.POST],
            integration=daphne_service_integration,
        )

        return

    def add_miatun_routes_to_api_gw(self, dot_love_api_gw, miatun_lambda):
        # Create DotLove Miatun Service lambda association
        miatun_service_integration = HttpLambdaIntegration(
            f"{self.stack_env}-dot-love-miatun-service", miatun_lambda
        )

        # Create Miatun API routes
        #
        # GET /ping
        # Healthcheck
        dot_love_api_gw.add_routes(
            path="/miatun/ping",
            methods=[apigw.HttpMethod.GET],
            integration=miatun_service_integration,
        )
        #
        # POST /sync
        # Re-gather delivered gifts from claims/items/users and upsert them
        # into the letters table (admin only, gated by Internal-Api-Key)
        dot_love_api_gw.add_routes(
            path="/miatun/sync",
            methods=[apigw.HttpMethod.POST],
            integration=miatun_service_integration,
        )
        #
        # GET/POST/PATCH/DELETE /letter
        # Letters CRUD (admin only, gated by Internal-Api-Key)
        dot_love_api_gw.add_routes(
            path="/miatun/letter",
            methods=[
                apigw.HttpMethod.GET,
                apigw.HttpMethod.POST,
                apigw.HttpMethod.PATCH,
                apigw.HttpMethod.DELETE,
            ],
            integration=miatun_service_integration,
        )
        #
        # POST /disjoin
        # Split a two-person letter into two individual letters (admin only,
        # gated by Internal-Api-Key)
        dot_love_api_gw.add_routes(
            path="/miatun/disjoin",
            methods=[apigw.HttpMethod.POST],
            integration=miatun_service_integration,
        )
        #
        # POST /send
        # Mail every READY_TO_SEND letter via Handwrytten in one checkout
        # (admin only, gated by Internal-Api-Key; not exposed in the UI)
        dot_love_api_gw.add_routes(
            path="/miatun/send",
            methods=[apigw.HttpMethod.POST],
            integration=miatun_service_integration,
        )
        #
        # POST /send-one
        # Mail a single letter via Handwrytten, e.g. a test card to
        # ourselves (admin only, gated by Internal-Api-Key)
        dot_love_api_gw.add_routes(
            path="/miatun/send-one",
            methods=[apigw.HttpMethod.POST],
            integration=miatun_service_integration,
        )

        return

    ###################################################
    # SES Config
    ###################################################
    def create_dot_love_ses_config_set(self, dot_love_gizmo_lambda):
        ses_config_set = ses.ConfigurationSet(
            self,
            f"{self.stack_env}-dot-love-gizmo-ses-configuration-set",
        )

        # Grant lambda role ses perms & share ses_id to function
        dot_love_gizmo_lambda["role"].attach_inline_policy(
            iam.Policy(
                self,
                f"{self.stack_env}-ses-policy",
                statements=[
                    iam.PolicyStatement(
                        actions=[
                            "ses:SendEmail",
                            "ses:SendTemplatedEmail",
                            "ses:SendRawEmail",
                            "ses:SendBulkTemplatedEmail",
                        ],
                        resources=["*"],
                    )
                ],
            )
        )

        # Add SES ID to Gizmo Service environment variables
        dot_love_gizmo_lambda["function"].add_environment(
            key="ses_config_id", value=ses_config_set.configuration_set_name
        )

        return ses_config_set

    ###################################################
    # DOT LOVE BUCKETS
    ###################################################
    def create_dot_love_ses_s3(self):
        lifecycle_rule = s3.LifecycleRule(
            id=f"{self.stack_env}-ses-notif-rule",
            expiration=Duration.days(30),
        )
        ses_s3_bucket = s3.Bucket(
            scope=self,
            id=f"{self.stack_env}-dot-love-ses-notif-s3",
            auto_delete_objects=True,
            removal_policy=RemovalPolicy.DESTROY,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            lifecycle_rules=[lifecycle_rule],
        )

        return {"bucket": ses_s3_bucket}

    def create_dot_love_registry_item_img_s3(self):
        registry_item_img_bucket = s3.Bucket(
            scope=self,
            id=f"{self.stack_env}-dot-love-registry-item-img-s3",
            auto_delete_objects=True,
            removal_policy=RemovalPolicy.DESTROY,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
        )

        return {"bucket": registry_item_img_bucket}

    def create_dot_love_website_media_etc_s3(self):
        website_media_etc_bucket = s3.Bucket(
            scope=self,
            id=f"{self.stack_env}-dot-love-website-media-etc-s3",
            auto_delete_objects=True,
            removal_policy=RemovalPolicy.DESTROY,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            cors=[
                s3.CorsRule(
                    allowed_methods=[
                        s3.HttpMethods.GET,
                    ],
                    allowed_origins=["*"],
                    allowed_headers=["*"],
                )
            ],
            enforce_ssl=True,
        )

        return {"bucket": website_media_etc_bucket}

    def create_dot_love_website_react_s3(self):
        website_react_bucket = s3.Bucket(
            scope=self,
            id=f"{self.stack_env}-dot-love-website-react-s3",
            auto_delete_objects=True,
            removal_policy=RemovalPolicy.DESTROY,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            cors=[
                s3.CorsRule(
                    allowed_methods=[
                        s3.HttpMethods.GET,
                    ],
                    allowed_origins=["*"],
                    allowed_headers=["*"],
                )
            ],
        )

        return {"bucket": website_react_bucket}

    def create_dot_love_game_assets_s3(self):
        game_assets_bucket = s3.Bucket(
            scope=self,
            id=f"{self.stack_env}-dot-love-game-assets-s3",
            auto_delete_objects=True,
            removal_policy=RemovalPolicy.DESTROY,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            cors=[
                s3.CorsRule(
                    allowed_methods=[
                        s3.HttpMethods.GET,
                    ],
                    allowed_origins=["*"],
                    allowed_headers=["*"],
                )
            ],
            enforce_ssl=True,
        )

        return {"bucket": game_assets_bucket}

    def create_dot_love_cdn(self, website_media_s3, website_react_s3, game_assets_s3, dot_love_cert):
        # Origin Access Identity (OAI) config
        media_oai = cloudfront.OriginAccessIdentity(
            self,
            f"{self.stack_env}-dot-love-media-origin-access-identity",
            comment=f"OAI for {self.stack_env}-dot-love-media-cdn",
        )
        website_media_s3["bucket"].grant_read(media_oai)

        game_assets_oai = cloudfront.OriginAccessIdentity(
            self,
            f"{self.stack_env}-dot-love-game-assets-origin-access-identity",
            comment=f"OAI for {self.stack_env}-dot-love-game-assets",
        )
        game_assets_s3["bucket"].grant_read(game_assets_oai)

        react_oai = cloudfront.OriginAccessIdentity(
            self,
            f"{self.stack_env}-dot-love-react-origin-access-identity",
            comment=f"OAI for {self.stack_env}-dot-love-react-cdn",
        )
        website_react_s3["bucket"].grant_read(react_oai)

        # Distribution for cdn.mitzimatthew.love (Media Bucket + Game Assets)
        media_distribution = cloudfront.Distribution(
            self,
            f"{self.stack_env}-dot-love-media-cdn",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3Origin(
                    website_media_s3["bucket"], origin_access_identity=media_oai
                ),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD,
            ),
            additional_behaviors={
                "/game/*": cloudfront.BehaviorOptions(
                    origin=origins.S3Origin(
                        game_assets_s3["bucket"], origin_access_identity=game_assets_oai
                    ),
                    viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                    allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD,
                    cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
                )
            },
            domain_names=["cdn.mitzimatthew.love"],
            certificate=dot_love_cert,
        )

        # Distribution for mitzimatthew.love (React App Bucket)
        react_distribution = cloudfront.Distribution(
            self,
            f"{self.stack_env}-dot-love-react-cdn",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3Origin(
                    website_react_s3["bucket"], origin_access_identity=react_oai
                ),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD,
                cached_methods=cloudfront.CachedMethods.CACHE_GET_HEAD,
                cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
            ),
            domain_names=["mitzimatthew.love", "www.mitzimatthew.love"],
            certificate=dot_love_cert,
            default_root_object="index.html",
            error_responses=[
                cloudfront.ErrorResponse(
                    http_status=403,
                    response_http_status=200,
                    response_page_path="/index.html",
                    ttl=Duration.seconds(0),
                ),
                cloudfront.ErrorResponse(
                    http_status=404,
                    response_http_status=200,
                    response_page_path="/index.html",
                    ttl=Duration.seconds(0),
                ),
            ],
        )

        # Outputs for the cname records
        CfnOutput(
            self,
            "create a CNAME record: host = cdn value",
            value=media_distribution.domain_name,
            description="The custom domain URL for the Media CloudFront distribution CNAME record value",
        )
        CfnOutput(
            self,
            "create a CNAME record: host = www value",
            value=react_distribution.domain_name,
            description="The custom domain URL for the React CloudFront distribution CNAME record value",
        )

        return {"media_cdn": media_distribution, "react_cdn": react_distribution}

    def obtain_ssm_client_secret(self, secret_name):
        secret = self.ssm.get_parameter(Name=secret_name, WithDecryption=True)
        return secret["Parameter"]["Value"]

    def create_global_dependency_layer(self):
        # External Package(s) (AWS Powertools, Twilio, Stripe)
        # NOTE: Generation guide:
        #   https://medium.com/geekculture/deploying-aws-lambda-layers-with-python-8b15e24bdad2
        #   So essentially, creating a `layer` folder, and running the following:
        #   pip3 install -r ~/code/dot-love/backend/infra/lambda/gizmo/requirements.txt --target ~/code/dot-love/backend/infra/lambda/gizmo/layer/python/lib/python3.11/site-packages
        self.global_lambda_layer = lambdaFx.LayerVersion(
            self,
            f"{self.stack_env}-global-layer",
            code=lambdaFx.AssetCode("infra/lambda/gizmo/layer/"),
            compatible_runtimes=[lambdaFx.Runtime.PYTHON_3_11],
        )

