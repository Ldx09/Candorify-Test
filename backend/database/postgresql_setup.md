## Postgresql Setup Guide ##
### will continue updating ###

** 1. Download & Install **
a. Go to the PostgreSQL download page website: [insert link here]

b. Click on device type to download the installer

c. Run the Setup Wizard
  - keep default installation directory
  - select add-on tools: PostgreSQL server, pgAdmin 4 (GUI tool), and Command Line Tools are checked
  - If prompted set super user password (default postgres user)
  - Leave the default port (5432)
  - complete the setup and finish installation


** 2. Connecting to PostgreSQL on Command Line **
a. open a new terminal or cmd/powershell (i used powershell through vs code)

b. run the following command:
  - >psql -U postgres

  *and enter the password you set up earlier
  //[insert what if pwd not prompted]
  //^this command logs you in as superuser


** 3. Creating Database **
a. run the following command to create the database:
  - > create database candorify;

b. run the following to connect to the database:
  - > \c candorify

c. now you can start creating tables 
  --> for the ones used for the candorify schema go to the schema file for the list of current tables


** 4. Creating a New User **
a. Run the command to create the new user:
  - > create user candorify_user with password '[insert password]';

b. Run to grant connection permissions:
  - > grant connect on database candorify to candorify_user;

c. connect to database for next set of permissions using:
  - > \c candorify

d. run the following:
  - > grant usage on schema public to candorify_user;
  - > grant select, insert, update, delete on all tables in schema public to candorify_user;
  - > grant create on schema public to candorify_user;
  - > alter default privileges in schema public grant select, insert, update, delete on tables to candorify_user;

e. Now when connecting to DB, use the following:
  - > psql -U candorify_user -d candorify;
